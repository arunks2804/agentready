"""The Gap Analysis Agent and the Coding Agent: one bounded tool loop, two sets of permissions.

Neither agent gets a shell. Each has an explicit tool list, a step limit and a time
limit. What they report is checked afterwards against files and test results.
"""
import json
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from . import checks, kg, llm, rag, sandbox, summarizer

RESULT_LIMIT = 5000
MAX_REPORT_ATTEMPTS = 3
BASELINE_TEST_COMMAND = "python -m unittest discover -s tests"


def _tool(name, description, properties, required=None):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required or list(properties)},
    }}


STRING = {"type": "string"}
READ_TOOLS = [
    _tool("list_files", "List the repository's files.", {"path": STRING}, []),
    _tool("read_file", "Read one file.", {"path": STRING}),
    _tool("search", "Find a piece of text across the repository.", {"text": STRING}),
    _tool("retrieve", "Retrieve relevant code and doc chunks by topic using semantic search. "
          "Use this before read_file to find the most relevant sections first.", {"topic": STRING}),
]


def run_loop(settings, model, system, prompt, tools, handlers, finish, max_steps, record, nudge=None, conclude=None, totals=None):
    """Returns the validated finish arguments, or None if the agent never finished.

    nudge says what is still missing when the agent stops calling tools. Once nothing
    is missing, or the steps run out, conclude asks for the structured result directly.
    totals, if given, is a dict that accumulates {"prompt_tokens", "completion_tokens"}.
    """
    messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
    deadline = time.monotonic() + settings["run_budget_s"]
    for step in range(1, max_steps + 1):
        messages = summarizer.maybe_compress(messages, settings, model, totals)
        if time.monotonic() > deadline:
            record({"step": step, "tool": None, "note": "Stopped: run time budget used up."})
            return conclude(messages, step) if conclude else None
        started = time.monotonic()
        reply = llm.chat(settings, model, messages, tools)
        message = reply.get("message", {})
        usage = reply.get("usage", {})
        if totals is not None:
            totals["prompt_tokens"] = totals.get("prompt_tokens", 0) + usage.get("prompt_tokens", 0)
            totals["completion_tokens"] = totals.get("completion_tokens", 0) + usage.get("completion_tokens", 0)
        call_ms = round((time.monotonic() - started) * 1000)
        calls = message.get("tool_calls") or []
        messages.append({k: message[k] for k in ("role", "content", "tool_calls") if k in message})
        if not calls:
            record({"step": step, "tool": None, "note": (message.get("content") or "").strip()[:1500], "ms": call_ms})
            missing = nudge() if nudge else None
            if conclude and not missing:
                return conclude(messages, step)
            messages.append({"role": "user", "content": missing or "Use a tool. Call the finishing tool when you are done."})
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
                if name == finish[0]:
                    result = finish[1](args)
                    record({"step": step, "tool": name, "args": args, "result": "Accepted.", "ms": call_ms})
                    return result
                if name not in handlers:
                    raise ValueError(f"Unknown tool {name}.")
                output = str(handlers[name](args))
            except (ValueError, KeyError, TypeError, ValidationError) as error:
                output = f"Error: {error}"
            record({"step": step, "tool": name, "args": args, "result": output[:RESULT_LIMIT], "ms": call_ms})
            messages.append({"role": "tool", "tool_name": name, "content": output[:RESULT_LIMIT]})
        warn_steps = {max(max_steps - 4, max_steps // 2), max_steps - 1}
        if step in warn_steps:
            remaining = max_steps - step
            messages.append({"role": "user", "content": f"IMPORTANT: {remaining} step(s) left. Stop reading and call submit_report NOW with your findings. Do not call any other tool."})
    record({"step": max_steps, "tool": None, "note": f"Stopped: reached the limit of {max_steps} steps."})
    return conclude(messages, max_steps) if conclude else None


# Gap Analysis Agent

class Citation(BaseModel):
    file: str = Field(min_length=1, max_length=300)
    quote: str = Field(min_length=3, max_length=400)


class ProposedFinding(BaseModel):
    title: str = Field(min_length=5, max_length=160)
    dimension: Literal["discovery", "code_understanding", "api_context", "build_environment",
                       "testing", "debugging", "delivery", "task_context"]
    severity: Literal["blocker", "high", "medium", "low"]
    certainty: Literal["confirmed", "hypothesis"]
    explanation: str = Field(min_length=10, max_length=900)
    recommendation: str = Field(min_length=5, max_length=600)
    evidence: list[Citation] = Field(min_length=1, max_length=10)
    existing_finding_id: int | None = None


class Report(BaseModel):
    findings: list[ProposedFinding] = Field(max_length=6)


GAP_SYSTEM = """You are the Gap Analysis Agent in AgentReady. Scripts have already checked objective facts such as whether files exist.
Your job is what scripts cannot judge: whether the documentation, API contract, and code are correct and usable by a coding agent.

You MUST investigate all 21 required checks below. For each one, read the relevant files and report a finding if the answer is NO or PARTIAL. If a check passes cleanly, move on — only report problems.

REQUIRED CHECKS (deep dives on what scripts already found exist):
1.  catalog_quality — Is the catalog description meaningful, or just a placeholder like "TODO"?
2.  codeowners_quality — Does CODEOWNERS actually reflect the real team structure?
3.  readme_quality — Does the README explain what the service does, its boundaries, and key conventions — or is it a stub?
4.  architecture_quality — Does the architecture doc explain components, data flow, and boundaries clearly?
5.  agent_guide_quality — Are the agent instructions complete enough for a coding agent to work from?
6.  api_spec_quality — Is the API contract complete, with all endpoints and fields documented?
7.  api_examples_quality — Are the examples in the contract realistic and correct?
8.  dependency_manifest_quality — Are dependencies current and complete?
9.  setup_completeness — Can someone actually follow the setup steps from scratch? Do the commands work?
10. env_vars_completeness — Are ALL env vars the code reads documented? Search for os.getenv and os.environ.
11. test_coverage — Do tests cover the main business flows and edge cases, not just trivial happy paths?
12. test_command_accuracy — Is the documented test command correct and does it actually run?
13. logging_quality — Is logging meaningful enough to debug production issues?
14. runbook_quality — Does the runbook cover actual failure scenarios a coding agent would encounter?
15. ci_quality — Does CI run meaningful checks or is it a stub?
16. definition_of_done_quality — Is the definition of done specific enough to guide a coding agent?
17. issue_template_quality — Do tickets capture enough context for a coding agent to understand the work?

REQUIRED CHECKS (additional — not covered by scripts):
18. api_drift — Compare every endpoint, field, and type in the API contract against the source code. Any mismatch is a finding.
19. downstream_dependencies — Search the code for HTTP calls, DB connections, external URLs. Are they documented? Are failure modes explained?
20. observability — Can a coding agent debug a failure without production access? Is structured logging and error context in place?
21. subtle_secrets — Search the code for embedded credentials, hardcoded tokens, connection strings with passwords, or API keys not read from env vars.

Method: list all files first. Then read EVERY relevant file — docs, API contract, all source files, all test files, env examples, CI config. Then go through each of the 21 checks systematically. Do not submit until you have investigated all 21.

Rules:
- Report only problems you can support. Every citation must quote one line copied exactly from a file you read.
- Use certainty "confirmed" when the quotes prove the problem, and "hypothesis" when they only suggest it.
- If an existing finding already covers the same root cause, set existing_finding_id to it instead of reporting a new one.
- Do not report anything that the script results already cover.
- Finish by calling submit_report, even if the list of findings is empty."""

SUBMIT_TOOL = _tool("submit_report", "Submit structured findings and finish.", {"findings": {
    "type": "array", "items": {"type": "object", "properties": {
        "title": STRING,
        "dimension": {"type": "string", "enum": [key for key, _ in checks.DIMENSIONS]},
        "severity": {"type": "string", "enum": ["blocker", "high", "medium", "low"]},
        "certainty": {"type": "string", "enum": ["confirmed", "hypothesis"]},
        "explanation": STRING, "recommendation": STRING, "existing_finding_id": {"type": "integer"},
        "evidence": {"type": "array", "items": {"type": "object", "properties": {"file": STRING, "quote": STRING}}},
    }}}})
RUN_CHECK_TOOL = _tool("run_check", f"Run one approved readiness script. Choose from: {', '.join(checks.CHECK_INDEX)}.",
                       {"check_id": STRING})
RUN_TESTS_TOOL = _tool("run_tests", "Run the service's unit tests in an isolated copy.", {})


def _gap_handlers(repo_path, workspace, settings, service_id=None):
    def run_check(args):
        check = checks.CHECK_INDEX[args["check_id"]]
        passed, evidence = check[4](checks.Repo(repo_path))
        return json.dumps({"passed": passed, "evidence": [e["detail"] for e in evidence]})

    def run_tests(_args):
        with tempfile.TemporaryDirectory(prefix="agentready-gap-") as tmp:
            work = sandbox.copy_repo(repo_path, Path(tmp) / "repo")
            result = sandbox.run_command(work, BASELINE_TEST_COMMAND, settings["test_timeout_s"])
        return f"exit {result['code']}\n{result['output']}"

    def retrieve(args):
        topic = args.get("topic", "")
        chunks = rag.search(service_id, topic) if service_id else []
        chunks = kg.rerank(service_id, chunks, topic) if service_id else chunks
        return rag.format_results(chunks) if chunks else workspace.search(topic)

    def read_file(a):
        path = a["path"]
        already_read = path in workspace.read_paths
        content = workspace.read_file(path)
        if already_read:
            content = content + "\n\n[You have already read this file. Stop reading files and call submit_report now with your findings.]"
        return content

    return {
        "list_files": lambda a: workspace.list_files(a.get("path", "")),
        "read_file": read_file,
        "search": lambda a: workspace.search(a["text"]),
        "retrieve": retrieve,
        "run_check": run_check, "run_tests": run_tests,
    }


def gap_analysis(settings, repo_path, prompt, existing_ids, record, totals=None, service_id=None):
    """Returns proposed findings. Citations that do not check out are sent back to the agent."""
    workspace = sandbox.Workspace(repo_path)

    # Pre-read all relevant files so the agent starts with full context.
    all_files = workspace.files()
    relevant = [f for f in all_files if (
        f.startswith("src/") or f.startswith("tests/") or f.startswith("docs/") or
        f.startswith(".github/") or
        f.lower() in ("readme.md", "agents.md", "claude.md", "codeowners",
                      ".env.example", ".env.sample", "catalog-info.yaml") or
        "openapi" in f.lower() or "config" in f.lower()
    )]
    file_context_parts = []
    for rel in relevant:
        content = workspace.read_file(rel)
        file_context_parts.append(f"=== {rel} ===\n{content[:3000]}")
    file_context = "\n\n".join(file_context_parts)
    prompt = prompt + f"\n\nALL RELEVANT FILES (already loaded for you):\n\n{file_context}\n\nNow investigate all 21 checks. Use search to find patterns in files not shown above (e.g. search for 'os.getenv', 'http', 'password'). Then call submit_report."

    attempts = []
    citation_stats = {"attempts": 0, "hallucinated": 0}

    def citation_problem(citation):
        """A quote found in another file the agent read is corrected. An invented one is never accepted."""
        if citation.file in workspace.read_paths and workspace.quote_in_file(citation.file, citation.quote):
            return None
        for other in sorted(workspace.read_paths):
            if workspace.quote_in_file(other, citation.quote):
                citation.file = other
                return None
        return f"This quote is not in any file you read: {citation.quote}"

    def finish(args):
        rows = args.get("findings") if isinstance(args, dict) else None
        for item in rows if isinstance(rows, list) else []:
            if isinstance(item, dict) and not item.get("existing_finding_id"):
                item.pop("existing_finding_id", None)
        report = Report.model_validate(args)
        attempts.append(1)
        all_files = workspace.files()
        required = [f for f in all_files if (
            f.startswith("src/") or f.startswith("tests/") or
            f.lower() in ("readme.md",) or "openapi" in f.lower()
        )]
        unread_required = [f for f in required if f not in workspace.read_paths]
        if unread_required and len(attempts) == 1:
            raise ValueError(f"You must read these files before submitting: {', '.join(unread_required)}. Use read_file on each one first.")
        problems, valid = [], []
        for finding in report.findings:
            for c in finding.evidence:
                citation_stats["attempts"] += 1
                problem = citation_problem(c)
                if problem:
                    citation_stats["hallucinated"] += 1
                    problems.append(problem)
            if finding.existing_finding_id is not None and finding.existing_finding_id not in existing_ids:
                problems.append(f"Finding {finding.existing_finding_id} does not exist.")
            if not [c for c in finding.evidence if citation_problem(c)]:
                valid.append(finding)
        if problems and len(attempts) < MAX_REPORT_ATTEMPTS:
            raise ValueError("Report rejected. Copy quotes exactly from the file. " + " ".join(problems))
        return Report(findings=valid)

    def unread():
        all_files = workspace.files()
        wanted = [f for f in all_files if (
            f.startswith("src/") or
            f.startswith("tests/") or
            f.startswith("docs/") or
            f.lower() in ("readme.md", "agents.md", "claude.md", ".env.example", ".env.sample", ".env.template") or
            "openapi" in f.lower() or
            "config" in f.lower()
        )]
        left = [f for f in wanted if f not in workspace.read_paths]
        return f"You have not read these files yet: {', '.join(left)}. Read them with read_file." if left else None

    def conclude(messages, step):
        """Asks for the report as schema-bound JSON. Its quotes face the same checks as a tool call."""
        messages.append({"role": "user", "content": "Call submit_report now with your findings. Use the tool — do not output JSON as text. Each quote must be one line copied exactly from a file you read."})
        for attempt in range(1, MAX_REPORT_ATTEMPTS + 1):
            started = time.monotonic()
            try:
                # Use the same hand-crafted schema as the main loop tool (no Pydantic
                # constraints like minLength/anyOf that strict APIs reject).
                reply = llm.chat(settings, settings["gap_model"], messages, [],
                                 schema=SUBMIT_TOOL["function"]["parameters"])
            except llm.LLMError as llm_err:
                record({"step": step + attempt, "tool": "submit_report", "ms": 0, "result": f"LLM error: {llm_err}"[:RESULT_LIMIT]})
                break
            u = reply.get("usage", {})
            if totals is not None:
                totals["prompt_tokens"] = totals.get("prompt_tokens", 0) + u.get("prompt_tokens", 0)
                totals["completion_tokens"] = totals.get("completion_tokens", 0) + u.get("completion_tokens", 0)
            message = reply.get("message", {})
            content = message.get("content") or ""
            entry = {"step": step + attempt, "tool": "submit_report", "ms": round((time.monotonic() - started) * 1000)}
            try:
                report = finish(json.loads(content))
                record({**entry, "args": {"findings": len(report.findings)}, "result": "Accepted."})
                return report
            except (ValueError, TypeError) as error:
                record({**entry, "result": f"Error: {error}"[:RESULT_LIMIT]})
                messages.append({"role": "user", "content": f"That report was rejected: {error}"[:RESULT_LIMIT]})
        return None

    tools = [*READ_TOOLS, RUN_CHECK_TOOL, RUN_TESTS_TOOL, SUBMIT_TOOL]
    handlers = _gap_handlers(repo_path, workspace, settings, service_id)
    result = run_loop(settings, settings["gap_model"], settings.get("system_prompt") or GAP_SYSTEM, prompt, tools, handlers,
                      ("submit_report", finish), settings["gap_max_steps"], record, nudge=unread, conclude=conclude, totals=totals)
    if totals is not None:
        totals["citation_attempts"] = citation_stats["attempts"]
        totals["hallucination_count"] = citation_stats["hallucinated"]
    return result


class Recheck(BaseModel):
    status: Literal["resolved", "still_present"]
    reason: str = Field(min_length=5, max_length=600)


def recheck(settings, repo_path, finding, record, totals=None):
    """Used only when a cited file changed, so the old quotes can no longer settle the question."""
    workspace = sandbox.Workspace(repo_path)
    cited = sorted({e["ref"] for e in finding["evidence"] if e.get("ref")})
    current = "\n\n".join(f"--- {rel} ---\n{workspace.read_file(rel)}" for rel in cited)
    prompt = (f"A finding was reported: {finding['title']}\nDetail: {finding['explanation']}\n\n"
              f"These are the cited files as they are now. Judge only from this text, not from the finding's wording:\n{current}\n\n"
              "Has the problem gone? Call report_recheck.")
    tool = _tool("report_recheck", "Report whether the problem is gone.",
                 {"status": {"type": "string", "enum": ["resolved", "still_present"]}, "reason": STRING})
    handlers = {"read_file": lambda a: workspace.read_file(a["path"]), "search": lambda a: workspace.search(a["text"])}
    return run_loop(settings, settings["gap_model"], GAP_SYSTEM.split("Rules:")[0], prompt,
                    [*READ_TOOLS[1:], tool], handlers, ("report_recheck", Recheck.model_validate),
                    settings["gap_max_steps"], record, totals=totals)


# Coding Agent

CODING_SYSTEM = """You are a coding agent working in an isolated copy of a repository.
Read the repository's documentation and code, make the change, then run the tests. If they fail, read the error and fix it.
To change a file, call write_file with its complete new content, including everything you are keeping.
Tests run with run_command. Find the right command in the repository's documentation. Only Python test commands are allowed.
When you are finished, call finish with a short summary and whether you believe the task is complete."""

CODING_TOOLS = [
    *READ_TOOLS,
    _tool("write_file", "Replace a file with new content, or create it.", {"path": STRING, "content": STRING}),
    _tool("run_command", "Run an allowed test command, such as python -m unittest.", {"command": STRING}),
    _tool("finish", "Finish the task.", {"summary": STRING, "believes_complete": {"type": "boolean"}}),
]


class Finish(BaseModel):
    summary: str = Field(default="", max_length=1000)
    believes_complete: bool = False


def verify(work, acceptance_dir, original, settings):
    """AgentReady's own verdict. It reads the diff and runs the tests itself; the model's report plays no part."""
    changed, diff = sandbox.repo_diff(original, work)
    source_changed = any(f.startswith("src/") for f in changed)
    test_changed = any(f.startswith("tests/") for f in changed)
    if source_changed:
        shutil.copytree(acceptance_dir, Path(work) / "tests", dirs_exist_ok=True)
    result = sandbox.run_command(work, BASELINE_TEST_COMMAND, settings["test_timeout_s"])
    ran = re.search(r"Ran (\d+) tests?", result["output"])
    checks_list = [
        {"name": "Source code changed", "passed": source_changed},
        {"name": "A test was added or changed", "passed": test_changed},
        {"name": "All tests pass, including AgentReady's acceptance tests", "passed": source_changed and result["code"] == 0},
    ]
    return {
        "passed": all(c["passed"] for c in checks_list), "checks": checks_list, "changed_files": changed, "diff": diff,
        "test_exit": result["code"], "test_output": result["output"], "tests_ran": int(ran.group(1)) if ran else 0,
    }


def coding_task(settings, repo_path, task, acceptance_dir, record, totals=None):
    with tempfile.TemporaryDirectory(prefix="agentready-coding-") as tmp:
        original = sandbox.copy_repo(repo_path, Path(tmp) / "original")
        work = sandbox.copy_repo(repo_path, Path(tmp) / "work")
        workspace = sandbox.Workspace(work, writable=True)

        last_exit = []

        def run_command(args):
            result = sandbox.run_command(work, args["command"], settings["test_timeout_s"])
            if result["code"] is not None:
                last_exit[:] = [result["code"]]
            return f"exit {result['code']}\n{result['output']}"

        def finish(args):
            """An agent with steps left keeps working. This steers it only; verify() still decides the result."""
            if last_exit != [0]:
                raise ValueError("The tests have not passed yet. Read the error, change the code and run them again.")
            return Finish.model_validate(args)

        handlers = {
            "list_files": lambda a: workspace.list_files(a.get("path", "")),
            "read_file": lambda a: workspace.read_file(a["path"]),
            "search": lambda a: workspace.search(a["text"]),
            "write_file": lambda a: workspace.write_file(a["path"], a["content"]),
            "run_command": run_command,
        }
        prompt = f"Task {task['id']}: {task['title']}\n\n{task['description']}"
        guide = Path(work) / "AGENTS.md"
        if guide.is_file():  # Coding agents load this file on start, which is the reason it exists.
            prompt += f"\n\nThe repository's AGENTS.md says:\n{guide.read_text(encoding='utf-8')[:sandbox.MAX_FILE_BYTES]}"
        final = run_loop(settings, settings["coding_model"], settings.get("system_prompt") or CODING_SYSTEM, prompt, CODING_TOOLS, handlers,
                         ("finish", finish), settings["coding_max_steps"], record, totals=totals)
        verdict = verify(work, acceptance_dir, original, settings)
    verdict["self_report"] = final.model_dump() if final else None
    return verdict
