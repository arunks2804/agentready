"""Fix Agent: given a gap finding, propose and apply a targeted fix to docs or code.

The fix agent is bounded:
- It may only write to files inside the service's repo path.
- It must call submit_fix with a structured proposal.
- It has a step limit and a time budget.

Usage (from jobs.py):
    result = fix_agent.run(service, finding, settings, model, record, totals)
"""
import difflib
import json
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from . import jira_client, llm, rag, summarizer

MAX_STEPS = 20
RESULT_LIMIT = 5000


def _tool(name, description, properties, required=None):
    return {"type": "function", "function": {
        "name": name,
        "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required or list(properties)},
    }}


STRING = {"type": "string"}

FIX_TOOLS = [
    _tool("list_files", "List files in the service repo.", {"path": STRING}, []),
    _tool("read_file", "Read a file from the service repo.", {"path": STRING}),
    _tool("search", "Search for text in the repo.", {"text": STRING}),
    _tool("write_file", "Write a file. Creates or overwrites. Path must be inside the service repo.",
          {"path": STRING, "content": STRING}),
    _tool("submit_fix", "Submit the fix proposal and finish.",
          {"fixed_files": {"type": "array", "items": STRING},
           "summary": STRING,
           "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
           "cant_fix": {"type": "boolean", "description": "Set true when this requires human action (API keys, external services, infra setup, deploy config). Provide step-by-step instructions in summary."}}),
]

FIX_SYSTEM = """You are the Fix Agent in AgentReady. You are given one gap finding and your job is to fix it.

BEFORE ANYTHING ELSE — read the finding title and decide: can I fix this by writing a file?

If the finding involves any of the following, call submit_fix IMMEDIATELY (step 1) with cant_fix=true and a numbered checklist for the human. Do NOT read files first:
  • CI/CD pipeline setup, GitHub Actions secrets or environment variables
  • External service registration (Stripe, payment gateways, SMS providers, OAuth apps)
  • Real API keys, tokens, or credentials of any kind
  • Kubernetes, Docker, Terraform, or cloud infra config (IAM, VPCs, DNS)
  • CODEOWNERS entries requiring real GitHub usernames you do not know
  • Idempotency or retry behavior that requires a database or persistent store (can't fake with in-memory)
  • Any finding whose recommendation says "configure", "register", "set up", or "enable" an external system

For everything else, proceed to fix by writing files.

Rules:
1. Act immediately — do not spend more than 3 steps reading files. The finding already tells you what is wrong and what to create.
2. If the finding says a file is MISSING (architecture doc, runbook, AGENTS.md, issue template, etc.), create it now with write_file. Do not read other files first looking for inspiration — write a reasonable file based on the finding's recommendation and the service name.
3. Fixes should be minimal and targeted — change only what the finding says is wrong.
   - If the gap is a missing file, create it.
   - If the gap is a doc/README error, fix the documentation.
   - If the gap is a code error, fix the code.
   - If the gap is a contract mismatch (OpenAPI vs code), fix the contract to match the code.
4. Write every changed or created file with write_file.
5. After making all changes, call submit_fix with the list of files you changed and a plain English summary.
6. Never introduce new APIs, new endpoints or new behaviour that the finding did not ask for.
7. If fixing requires a human decision — e.g. the README claims Stripe but no Stripe code exists (remove the claim? or add Stripe?), or test coverage is thin (which flows are most important to test?) — call submit_fix with confidence "low" and cant_fix false. In the summary, clearly state: what the ambiguity is, and 2-3 concrete options the human can choose from. The human will pick one, then re-run the fix agent.
8. If fixing is impossible for an agent (see the list at the top), call submit_fix with cant_fix=true and confidence "low". Write the summary as a clear numbered step-by-step checklist the human can follow. Be specific: exact file paths, exact commands, exact field names.
9. You have 20 steps. Do not waste them re-reading the same files.
10. You MUST always call submit_fix before finishing — even if you could not fix anything. If you ran out of time or ideas, call submit_fix with confidence "low" explaining exactly what you tried and what a human should do instead. Never exit without calling submit_fix."""


class FixProposal(BaseModel):
    fixed_files: list[str] = Field(max_length=10)
    summary: str = Field(min_length=10, max_length=800)
    confidence: Literal["high", "medium", "low"]
    cant_fix: bool = False


def _make_diff(original: str, updated: str, path: str) -> str:
    return "".join(difflib.unified_diff(
        original.splitlines(keepends=True),
        updated.splitlines(keepends=True),
        fromfile=f"a/{path}", tofile=f"b/{path}",
    ))


def run(service: dict, finding: dict, settings: dict, model: str, record, totals=None,
        human_decision: str | None = None, human_instruction: str | None = None) -> dict | None:
    """Run the fix agent for one finding. Returns a fix result dict or None."""
    repo_path = Path(service["path"]).resolve()

    def _safe_path(rel: str) -> Path:
        p = (repo_path / rel).resolve()
        if not str(p).startswith(str(repo_path)):
            raise ValueError(f"Path outside repo: {rel}")
        return p

    file_cache: dict[str, str] = {}  # original content before writes

    def _list_files(args):
        base = _safe_path(args.get("path", ".")) if args.get("path") else repo_path
        if base.is_file():
            return str(base.relative_to(repo_path))
        lines = []
        for p in sorted(base.rglob("*")):
            if p.is_file() and not any(part.startswith(".") for part in p.parts):
                lines.append(str(p.relative_to(repo_path)))
        return "\n".join(lines[:200])

    def _read_file(args):
        p = _safe_path(args["path"])
        if not p.is_file():
            return f"File not found: {args['path']}"
        text = p.read_text(encoding="utf-8", errors="replace")
        rel = str(p.relative_to(repo_path))
        if rel not in file_cache:
            file_cache[rel] = text
        return text[:8000]

    def _search(args):
        needle = args["text"].lower()
        hits = []
        for p in sorted(repo_path.rglob("*")):
            if p.is_file() and not any(part.startswith(".") for part in p.parts):
                try:
                    text = p.read_text(encoding="utf-8", errors="replace")
                    for i, line in enumerate(text.splitlines(), 1):
                        if needle in line.lower():
                            hits.append(f"{p.relative_to(repo_path)}:{i}: {line.rstrip()}")
                except Exception:
                    pass
        return "\n".join(hits[:60]) if hits else "No matches found."

    def _write_file(args):
        p = _safe_path(args["path"])
        rel = str(p.relative_to(repo_path))
        if rel not in file_cache and p.is_file():
            file_cache[rel] = p.read_text(encoding="utf-8", errors="replace")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(args["content"], encoding="utf-8")
        return f"Written: {rel}"

    def _submit_fix(args):
        proposal = FixProposal(**args)
        return proposal

    handlers = {
        "list_files": _list_files,
        "read_file": _read_file,
        "search": _search,
        "write_file": _write_file,
    }

    # Fast-path: detect cant_fix patterns in Python before calling the LLM.
    # This saves 20 wasted steps for findings the agent can never resolve.
    _CANT_FIX_PATTERNS = [
        # Infra / CI
        ("ci", "pipeline"),
        ("ci", "workflow"),
        ("ci", "configuration"),
        ("github actions",),
        ("secret",),
        ("credential",),
        ("api key",),
        # Payment / external
        ("stripe",),
        ("payment gateway",),
        ("oauth",),
        # Cloud infra
        ("kubernetes",),
        ("terraform",),
        ("iam role",),
        ("dns",),
        # Design decisions / ambiguous content
        ("idempotency key",),
        ("idempotency",),
        ("external service",),
    ]
    _title_lower = (finding.get("title", "") + " " + finding.get("recommendation", "")).lower()
    _check_lower = finding.get("check_id", "").lower()
    for pattern in _CANT_FIX_PATTERNS:
        if all(word in _title_lower or word in _check_lower for word in pattern):
            rec = finding.get("recommendation", finding.get("title", ""))
            instructions = (
                f"This finding requires human action — the fix agent cannot resolve it automatically.\n\n"
                f"Steps to resolve:\n"
                f"1. Review the finding: {finding.get('title', '')}\n"
                f"2. Follow the recommendation: {rec}\n"
                f"3. Make the change manually in your repository or external system.\n"
                f"4. Click 'Done' in AgentReady to mark this resolved."
            )
            return {
                "fixed_files": [],
                "summary": instructions,
                "confidence": "low",
                "cant_fix": True,
                "diffs": [],
                "finding_id": finding.get("id"),
            }

    # Optionally enrich from Jira story — the team may have added context there
    jira_context = ""
    jira_key = finding.get("jira_key")
    if jira_key:
        try:
            story = jira_client.get_story(jira_key)
            if story.get("description"):
                jira_context = f"\nJira story {jira_key} additional context:\n{story['description'][:600]}\n"
        except jira_client.JiraError:
            pass

    # Build the finding summary for the prompt
    evidence_lines = []
    for ev in finding.get("evidence", []):
        evidence_lines.append(f'  File: {ev.get("file", "?")}  Quote: {ev.get("quote", "?")}')
    evidence_text = "\n".join(evidence_lines) if evidence_lines else "  (no evidence recorded)"

    # Hint the agent toward the target file path so it doesn't waste steps searching
    _FILE_HINTS = {
        "architecture_doc":      "docs/architecture.md",
        "agent_guide":           "AGENTS.md",
        "runbook":               "docs/runbook.md",
        "definition_of_done":    "CONTRIBUTING.md",
        "issue_template":        ".github/ISSUE_TEMPLATE/bug_report.md",
        "ci_config":             ".github/workflows/ci.yml",
        "codeowners":            "CODEOWNERS",
        "api_spec":              "openapi.yaml",
        "dependency_manifest":   "requirements.txt",
    }
    check_id = finding.get("check_id", "")
    file_hint = _FILE_HINTS.get(check_id, "")
    file_hint_line = f"\nTarget file to create/edit: {file_hint}" if file_hint else ""

    decision_line = f"\nHuman decision: {human_decision}\nExecute this option — do not ask again, do not flag as low confidence." if human_decision else ""
    instruction_line = f"\nHuman override: The human has changed the fix instructions. Use this instead of the original recommendation:\n{human_instruction}" if human_instruction else ""

    effective_recommendation = human_instruction if human_instruction else finding.get("recommendation", "")

    prompt = f"""Gap finding to fix:

Title: {finding.get("title", "")}
Dimension: {finding.get("dimension", "")}
Severity: {finding.get("severity", "")}
Explanation: {finding.get("explanation", "")}
Recommendation: {effective_recommendation}
{file_hint_line}{decision_line}{instruction_line}

Evidence:
{evidence_text}

Repo path: {repo_path}
{jira_context}
Make the minimal fix, write the file(s) with write_file, then call submit_fix."""

    messages = [
        {"role": "system", "content": settings.get("system_prompt") or FIX_SYSTEM},
        {"role": "user", "content": prompt},
    ]
    deadline = time.monotonic() + settings.get("run_budget_s", 1200)

    result: FixProposal | None = None
    for step in range(1, MAX_STEPS + 1):
        messages = summarizer.maybe_compress(messages, settings, model, totals)
        if time.monotonic() > deadline:
            record({"step": step, "tool": None, "note": "Fix agent: time budget exhausted."})
            break
        started = time.monotonic()
        try:
            reply = llm.chat(settings, model, messages, FIX_TOOLS)
        except llm.LLMError as e:
            record({"step": step, "tool": None, "note": f"Fix agent LLM error: {e}"})
            break
        message = reply.get("message", {})
        usage = reply.get("usage", {})
        if totals is not None:
            totals["prompt_tokens"] = totals.get("prompt_tokens", 0) + usage.get("prompt_tokens", 0)
            totals["completion_tokens"] = totals.get("completion_tokens", 0) + usage.get("completion_tokens", 0)
        call_ms = round((time.monotonic() - started) * 1000)
        calls = message.get("tool_calls") or []
        messages.append({k: message[k] for k in ("role", "content", "tool_calls") if k in message})

        if not calls:
            note = (message.get("content") or "").strip()[:1500]
            record({"step": step, "tool": None, "note": note, "ms": call_ms})
            messages.append({"role": "user", "content": "Use a tool. Call submit_fix when done."})
            continue

        for call in calls:
            name = call["function"]["name"]
            args = call["function"].get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            try:
                if name == "submit_fix":
                    proposal = _submit_fix(args)
                    record({"step": step, "tool": name, "args": args, "result": "Accepted.", "ms": call_ms})
                    result = proposal
                    break
                if name not in handlers:
                    raise ValueError(f"Unknown tool {name}.")
                output = str(handlers[name](args))
            except (ValueError, KeyError, TypeError, ValidationError) as error:
                output = f"Error: {error}"
                record({"step": step, "tool": name, "args": args, "result": output, "ms": call_ms})
                messages.append({"role": "tool", "tool_name": name, "content": output})
                continue
            record({"step": step, "tool": name, "args": args, "result": output[:RESULT_LIMIT], "ms": call_ms})
            messages.append({"role": "tool", "tool_name": name, "content": output[:RESULT_LIMIT]})
        if result is not None:
            break

    if result is None:
        # Agent exited without calling submit_fix — give actionable options to the human
        rec = finding.get("recommendation", "")
        title = finding.get("title", "")
        result = FixProposal(
            fixed_files=[],
            summary=(
                f"The fix agent could not complete this automatically after {MAX_STEPS} steps.\n\n"
                f"Finding: {title}\n\n"
                f"Options for you to choose from:\n"
                f"A) Follow the recommendation directly: {rec}\n"
                f"B) Mark as won't fix if this doesn't apply to your service.\n"
                f"C) Provide more specific instructions and re-run the fix agent."
            ),
            confidence="low",
        )

    # Build diffs for each changed file
    diffs = []
    for rel in result.fixed_files:
        try:
            p = _safe_path(rel)
            if p.is_file():
                new_text = p.read_text(encoding="utf-8", errors="replace")
                original = file_cache.get(rel, "")
                diff = _make_diff(original, new_text, rel)
                if diff:
                    diffs.append({"file": rel, "diff": diff})
        except Exception:
            pass

    return {
        "fixed_files": result.fixed_files,
        "summary": result.summary,
        "confidence": result.confidence,
        "cant_fix": result.cant_fix,
        "diffs": diffs,
        "finding_id": finding.get("id"),
    }
