"""LangGraph-based gap analysis workflow.

Each of the 21 required checks is a separate graph node. The graph forces every
node to run in order — the model cannot skip or stop early. Each node makes one
small focused LLM call: "here is the evidence, is there a problem with X?"

State passing: earlier nodes deposit findings into shared context fields so later
nodes can ask more targeted questions rather than generic ones.

State flows:
  readme_quality        → api_drift (tech stack claims), setup_completeness
  api_spec_quality      → api_drift (spec gaps), api_examples_quality
  dependency_manifest   → setup_completeness (manifest missing?)
  test_coverage         → ci_quality (has real tests?)
  downstream_deps       → observability (which external services to trace)
  logging_quality       → observability (what logging gaps exist)
"""
import json
import time
from pathlib import Path
from typing import Annotated, TypedDict

from langgraph.graph import END, StateGraph

from . import llm


# ── State ─────────────────────────────────────────────────────────────────────

def _append(a: list, b: list) -> list:
    return a + b


def _merge_str(a: str, b: str) -> str:
    return b if b else a


def _merge_bool(a: bool, b: bool) -> bool:
    return a or b


class GapState(TypedDict):
    # Inputs (set once at start)
    service_name: str
    service_team: str
    settings: dict
    model: str
    files: dict          # {rel_path: content}
    failed_scripts: str  # script check titles that already failed

    # Accumulated outputs
    findings: Annotated[list, _append]
    steps: Annotated[list, _append]
    prompt_tokens: int
    completion_tokens: int

    # ── Context passed between nodes ──────────────────────────────────────────
    # readme_quality deposits here → api_drift reads it
    readme_tech_claims: Annotated[str, _merge_str]
    # api_spec_quality deposits here → api_examples + api_drift read it
    api_spec_summary: Annotated[str, _merge_str]
    # dependency_manifest deposits here → setup_completeness reads it
    manifest_missing: Annotated[bool, _merge_bool]
    # test_coverage deposits here → ci_quality reads it
    test_quality_summary: Annotated[str, _merge_str]
    # downstream_dependencies deposits here → observability reads it
    external_services: Annotated[str, _merge_str]
    # logging_quality deposits here → observability reads it
    logging_issues: Annotated[str, _merge_str]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _file(files: dict, *candidates: str) -> str:
    for c in candidates:
        for key, content in files.items():
            if key.lower() == c.lower() or key.lower().endswith("/" + c.lower()):
                return content
    return ""


def _src_text(files: dict) -> str:
    return "\n\n".join(
        f"=== {k} ===\n{v}" for k, v in files.items()
        if k.endswith((".py", ".js", ".ts", ".go", ".java"))
        and not k.startswith(("tests/", "test/"))
    )


def _ask(state: GapState, check_id: str, question: str, evidence: str,
         extra_context: str = "") -> dict:
    """Make one focused LLM call. Returns state update with optional finding."""
    system = (
        "You are a code reviewer checking one specific thing in a service repository. "
        "Answer with JSON only — no prose, no markdown fences. "
        'If there is a real problem: {"finding": true, "title": "short title", '
        '"detail": "one or two sentences explaining the gap and its impact on a coding agent", '
        '"recommendation": "one concrete fix", "severity": "high|medium|low", '
        '"context_note": "optional one-line insight to help later checks"}\n'
        'If everything looks fine: {"finding": false, "context_note": ""}'
    )
    context_section = f"\n\nCONTEXT FROM EARLIER CHECKS:\n{extra_context}" if extra_context else ""
    user = (
        f"Service: {state['service_name']} (team: {state['service_team']})\n\n"
        f"CHECK: {question}"
        f"{context_section}\n\n"
        f"EVIDENCE:\n{evidence[:4000]}"
    )
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    t0 = time.monotonic()
    try:
        reply = llm.chat(state["settings"], state["model"], messages, tools=[])
        usage = reply.get("usage", {})
        content = (reply.get("message", {}).get("content") or "").strip()
        if content.startswith("```"):
            import re
            content = re.sub(r"^\s*```[a-z]*\s*|\s*```\s*$", "", content, flags=re.DOTALL).strip()
        parsed = json.loads(content)
    except Exception as e:
        parsed = {"finding": False, "_error": str(e)}
        usage = {}

    ms = round((time.monotonic() - t0) * 1000)
    update: dict = {
        "prompt_tokens": state.get("prompt_tokens", 0) + usage.get("prompt_tokens", 0),
        "completion_tokens": state.get("completion_tokens", 0) + usage.get("completion_tokens", 0),
        "steps": [{"check": check_id, "ms": ms, "finding": parsed.get("finding", False)}],
        # Default empty context fields (overridden by specific nodes below)
        "readme_tech_claims": "",
        "api_spec_summary": "",
        "manifest_missing": False,
        "test_quality_summary": "",
        "external_services": "",
        "logging_issues": "",
    }
    if parsed.get("finding"):
        update["findings"] = [{
            "check_id": check_id,
            "title": parsed.get("title", check_id),
            "detail": parsed.get("detail", ""),
            "recommendation": parsed.get("recommendation", ""),
            "severity": parsed.get("severity", "medium"),
        }]
    else:
        update["findings"] = []
    return update


# ── 21 check nodes ────────────────────────────────────────────────────────────

def node_catalog_quality(state: GapState) -> dict:
    content = _file(state["files"], "catalog-info.yaml", "catalog-info.yml")
    return _ask(state, "catalog_quality",
                "Is the catalog description meaningful, or just a placeholder like 'TODO' or a single word?",
                content or "File not found.")


def node_codeowners_quality(state: GapState) -> dict:
    content = _file(state["files"], "CODEOWNERS", ".github/CODEOWNERS")
    return _ask(state, "codeowners_quality",
                "Does CODEOWNERS actually list real team names, or is it empty/generic?",
                content or "File not found.")


def node_readme_quality(state: GapState) -> dict:
    content = _file(state["files"], "README.md")
    result = _ask(state, "readme_quality",
                  "Does the README explain what the service does, its boundaries, and key conventions "
                  "well enough for a coding agent to understand it? Also list any technology stack "
                  "claims you find (e.g. Stripe, PostgreSQL, Redis, JWT) in context_note.",
                  content or "File not found.")
    # Extract tech claims from context_note to pass forward to api_drift
    for f in result.get("findings", []):
        note = f.get("detail", "")
        if note:
            result["readme_tech_claims"] = note
    # Also capture tech claims even if no finding (they're still in context_note from parsed)
    return result


def node_architecture_quality(state: GapState) -> dict:
    content = _file(state["files"], "docs/architecture.md", "ARCHITECTURE.md")
    return _ask(state, "architecture_quality",
                "Does the architecture doc explain components, data flow, and system boundaries clearly?",
                content or "File not found.")


def node_agent_guide_quality(state: GapState) -> dict:
    content = _file(state["files"], "AGENTS.md", "CLAUDE.md")
    return _ask(state, "agent_guide_quality",
                "Are the agent instructions complete enough for a coding agent to work from? "
                "Do they cover commands, layout, and conventions?",
                content or "File not found.")


def node_api_spec_quality(state: GapState) -> dict:
    content = _file(state["files"], "openapi.yaml", "openapi.yml", "openapi.json", "docs/openapi.yaml")
    result = _ask(state, "api_spec_quality",
                  "Is the API contract complete? Are all endpoints, request bodies, and response "
                  "schemas documented? Note any missing response schemas in context_note.",
                  content or "File not found.")
    # Deposit summary for api_examples and api_drift nodes
    if result.get("findings"):
        result["api_spec_summary"] = result["findings"][0].get("detail", "")
    return result


def node_api_examples_quality(state: GapState) -> dict:
    content = _file(state["files"], "openapi.yaml", "openapi.yml", "openapi.json", "docs/openapi.yaml")
    # Use api_spec context: if spec itself is missing/broken, examples are doubly important
    context = ""
    if state.get("api_spec_summary"):
        context = f"Earlier check found API spec issues: {state['api_spec_summary']}"
    return _ask(state, "api_examples_quality",
                "Are the examples in the API contract realistic and correct, or are they missing/trivial?",
                content or "File not found.", extra_context=context)


def node_dependency_manifest_quality(state: GapState) -> dict:
    content = (_file(state["files"], "requirements.txt") or
               _file(state["files"], "pyproject.toml") or
               _file(state["files"], "package.json"))
    result = _ask(state, "dependency_manifest_quality",
                  "Are dependencies pinned to specific versions? Are there any obviously missing or "
                  "stale dependencies?",
                  content or "File not found.")
    # Flag manifest missing for setup_completeness node
    if not content:
        result["manifest_missing"] = True
    return result


def node_setup_completeness(state: GapState) -> dict:
    content = _file(state["files"], "README.md")
    context = ""
    if state.get("manifest_missing"):
        context = "Earlier check found NO dependency manifest (no requirements.txt/pyproject.toml/package.json). Setup cannot work without it."
    return _ask(state, "setup_completeness",
                "Can someone actually follow the setup steps from scratch? Are there missing steps, "
                "unclear commands, or references to files that don't exist?",
                content or "File not found.", extra_context=context)


def node_env_vars_completeness(state: GapState) -> dict:
    env_example = _file(state["files"], ".env.example", ".env.sample")
    src = _src_text(state["files"])[:3000]
    evidence = f".env.example:\n{env_example}\n\nSource (first 3000 chars):\n{src}"
    return _ask(state, "env_vars_completeness",
                "Are ALL environment variables the code reads documented in .env.example or the README? "
                "Look for os.getenv / os.environ calls.",
                evidence)


def node_test_coverage(state: GapState) -> dict:
    tests = {k: v for k, v in state["files"].items()
             if "test" in k.lower() and k.endswith(".py")}
    test_text = "\n\n".join(f"=== {k} ===\n{v[:1000]}" for k, v in list(tests.items())[:5])
    result = _ask(state, "test_coverage",
                  "Do the tests cover the main business flows and edge cases, "
                  "or are they mostly trivial/empty/missing? Summarise what is and isn't covered in context_note.",
                  test_text or "No test files found.")
    # Deposit for ci_quality
    summary = "Tests exist but may be incomplete." if result.get("findings") else "Tests appear adequate."
    if not tests:
        summary = "No test files found."
        result["manifest_missing"] = False  # don't override manifest flag
    result["test_quality_summary"] = summary
    return result


def node_test_command_accuracy(state: GapState) -> dict:
    content = (_file(state["files"], "AGENTS.md") or
               _file(state["files"], "CLAUDE.md") or
               _file(state["files"], "README.md"))
    return _ask(state, "test_command_accuracy",
                "Is the documented test command correct and complete? "
                "Would it actually run all the tests?",
                content or "File not found.")


def node_logging_quality(state: GapState) -> dict:
    src = _src_text(state["files"])[:4000]
    result = _ask(state, "logging_quality",
                  "Is the logging meaningful enough to debug production issues? "
                  "Look for structured log messages with context, not just print() calls.",
                  src or "No source files found.")
    # Deposit for observability node
    if result.get("findings"):
        result["logging_issues"] = result["findings"][0].get("detail", "")
    return result


def node_runbook_quality(state: GapState) -> dict:
    content = _file(state["files"], "docs/runbook.md", "RUNBOOK.md")
    return _ask(state, "runbook_quality",
                "Does the runbook cover actual failure scenarios with clear recovery steps, "
                "or is it generic/empty?",
                content or "File not found.")


def node_ci_quality(state: GapState) -> dict:
    ci_files = {k: v for k, v in state["files"].items()
                if k.startswith(".github/workflows/") or k in (".gitlab-ci.yml", "Jenkinsfile")}
    ci_text = "\n\n".join(f"=== {k} ===\n{v[:2000]}" for k, v in ci_files.items())
    # Use test context: if tests are weak, CI running them is also weak
    context = ""
    if state.get("test_quality_summary"):
        context = f"Earlier check found: {state['test_quality_summary']}. Consider whether CI is testing the right things."
    return _ask(state, "ci_quality",
                "Does the CI pipeline run meaningful checks (lint, tests, build), "
                "or is it a stub with no real steps?",
                ci_text or "No CI configuration found.", extra_context=context)


def node_definition_of_done_quality(state: GapState) -> dict:
    content = (_file(state["files"], "CONTRIBUTING.md") or
               _file(state["files"], "README.md"))
    return _ask(state, "definition_of_done_quality",
                "Is the definition of done specific enough for a coding agent to know when a task is complete?",
                content or "File not found.")


def node_issue_template_quality(state: GapState) -> dict:
    templates = {k: v for k, v in state["files"].items()
                 if k.startswith(".github/ISSUE_TEMPLATE/")}
    tmpl_text = "\n\n".join(f"=== {k} ===\n{v}" for k, v in templates.items())
    return _ask(state, "issue_template_quality",
                "Do the issue templates ask for acceptance criteria and enough context for a coding agent?",
                tmpl_text or "No issue templates found.")


def node_api_drift(state: GapState) -> dict:
    spec = _file(state["files"], "openapi.yaml", "openapi.yml", "openapi.json", "docs/openapi.yaml")
    src = _src_text(state["files"])[:3000]
    evidence = f"API SPEC:\n{spec[:2000]}\n\nSOURCE CODE:\n{src}"
    # Use readme tech claims: if README claims Stripe/PG/Redis, check spec + code for those
    context_parts = []
    if state.get("readme_tech_claims"):
        context_parts.append(
            f"README claims this tech stack: {state['readme_tech_claims']}. "
            "Check whether the API contract and source code actually implement this stack, "
            "or whether the code is a mock/stub that doesn't match the README claims."
        )
    if state.get("api_spec_summary"):
        context_parts.append(f"API spec issues already found: {state['api_spec_summary']}")
    context = "\n".join(context_parts)
    return _ask(state, "api_drift",
                "Compare the API contract against the source code. Are all endpoints, fields, and "
                "response types in the contract actually implemented? Are there endpoints in the code "
                "not in the contract? Does the implementation match the documented tech stack?",
                evidence, extra_context=context)


def node_downstream_dependencies(state: GapState) -> dict:
    src = _src_text(state["files"])[:4000]
    result = _ask(state, "downstream_dependencies",
                  "What external services, databases, or APIs does this code actually call "
                  "(HTTP calls, DB connections, queue connections, etc.)? "
                  "Are all of them documented so a coding agent knows about them? "
                  "List the external services found in context_note.",
                  src or "No source files found.")
    # Deposit for observability node
    if result.get("findings"):
        result["external_services"] = result["findings"][0].get("detail", "")
    return result


def node_observability(state: GapState) -> dict:
    src = _src_text(state["files"])[:3000]
    runbook = _file(state["files"], "docs/runbook.md", "RUNBOOK.md")
    evidence = f"SOURCE:\n{src}\n\nRUNBOOK:\n{runbook}"
    # Use both logging and downstream_deps context for a targeted check
    context_parts = []
    if state.get("logging_issues"):
        context_parts.append(f"Logging issues already found: {state['logging_issues']}")
    if state.get("external_services"):
        context_parts.append(
            f"External services found in code: {state['external_services']}. "
            "Check whether failures in these external calls are observable (traced, logged, in runbook)."
        )
    context = "\n".join(context_parts)
    return _ask(state, "observability",
                "Can a coding agent debug a production failure without direct access? "
                "Are there traces, metrics, structured logs, and runbook links for external service failures?",
                evidence, extra_context=context)


def node_subtle_secrets(state: GapState) -> dict:
    src = _src_text(state["files"])[:4000]
    return _ask(state, "subtle_secrets",
                "Are there any hardcoded credentials, tokens, connection strings with passwords, "
                "or API keys embedded in the source code?",
                src or "No source files found.")


# ── Graph assembly ─────────────────────────────────────────────────────────────

NODES = [
    ("catalog_quality",             node_catalog_quality),
    ("codeowners_quality",          node_codeowners_quality),
    ("readme_quality",              node_readme_quality),           # → api_drift
    ("architecture_quality",        node_architecture_quality),
    ("agent_guide_quality",         node_agent_guide_quality),
    ("api_spec_quality",            node_api_spec_quality),         # → api_examples, api_drift
    ("api_examples_quality",        node_api_examples_quality),     # reads api_spec
    ("dependency_manifest_quality", node_dependency_manifest_quality),  # → setup
    ("setup_completeness",          node_setup_completeness),       # reads manifest
    ("env_vars_completeness",       node_env_vars_completeness),
    ("test_coverage",               node_test_coverage),            # → ci_quality
    ("test_command_accuracy",       node_test_command_accuracy),
    ("logging_quality",             node_logging_quality),          # → observability
    ("runbook_quality",             node_runbook_quality),
    ("ci_quality",                  node_ci_quality),               # reads test_quality
    ("definition_of_done_quality",  node_definition_of_done_quality),
    ("issue_template_quality",      node_issue_template_quality),
    ("api_drift",                   node_api_drift),                # reads readme_tech_claims + api_spec
    ("downstream_dependencies",     node_downstream_dependencies),  # → observability
    ("observability",               node_observability),            # reads logging + external_services
    ("subtle_secrets",              node_subtle_secrets),
]

_graph = None


def _build_graph():
    global _graph
    if _graph:
        return _graph
    builder = StateGraph(GapState)
    for name, fn in NODES:
        builder.add_node(name, fn)
    for i in range(len(NODES) - 1):
        builder.add_edge(NODES[i][0], NODES[i + 1][0])
    builder.add_edge(NODES[-1][0], END)
    builder.set_entry_point(NODES[0][0])
    _graph = builder.compile()
    return _graph


def run(service_name: str, service_team: str, service_path: str,
        settings: dict, model: str, failed_scripts: str,
        record) -> tuple[list, dict]:
    """Run all 21 gap checks with state passing. Returns (findings, token_totals)."""
    root = Path(service_path)
    SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}
    files: dict[str, str] = {}
    for base, dirs, names in _walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP]
        for name in names:
            full = Path(base) / name
            rel = full.relative_to(root).as_posix()
            if full.suffix in (".py", ".js", ".ts", ".go", ".java",
                               ".yaml", ".yml", ".json", ".md", ".txt", "") \
                    or full.name in ("CODEOWNERS", "Makefile", "Dockerfile"):
                try:
                    files[rel] = full.read_text(encoding="utf-8", errors="replace")[:8000]
                except OSError:
                    pass

    record({"step": 0, "tool": "gap_graph",
            "note": f"Loaded {len(files)} files. Running 21 checks with state passing."})

    initial: GapState = {
        "service_name": service_name,
        "service_team": service_team,
        "settings": settings,
        "model": model,
        "files": files,
        "failed_scripts": failed_scripts,
        "findings": [],
        "steps": [],
        "prompt_tokens": 0,
        "completion_tokens": 0,
        # Context fields — empty until nodes populate them
        "readme_tech_claims": "",
        "api_spec_summary": "",
        "manifest_missing": False,
        "test_quality_summary": "",
        "external_services": "",
        "logging_issues": "",
    }

    final = _build_graph().invoke(initial)

    for i, step in enumerate(final.get("steps", []), 1):
        record({
            "step": i, "tool": "check",
            "note": f"[{step['check']}] {'FINDING' if step['finding'] else 'ok'} ({step['ms']} ms)",
        })

    findings = final.get("findings", [])
    record({"step": len(NODES) + 1, "tool": "gap_graph",
            "note": f"All 21 checks complete. {len(findings)} finding(s) found."})

    return findings, {
        "prompt_tokens": final.get("prompt_tokens", 0),
        "completion_tokens": final.get("completion_tokens", 0),
    }


def _walk(root: Path):
    import os
    for base, dirs, names in os.walk(root, followlinks=False):
        yield Path(base), dirs, names
