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

MAX_STEPS = 12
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
           "confidence": {"type": "string", "enum": ["high", "medium", "low"]}}),
]

FIX_SYSTEM = """You are the Fix Agent in AgentReady. You are given one gap finding and your job is to fix it.

Rules:
1. Read the files mentioned in the finding's evidence before making any change.
2. Fixes should be minimal and targeted — change only what the finding says is wrong.
   - If the gap is a doc/README error, fix the documentation.
   - If the gap is a code error, fix the code.
   - If the gap is a contract mismatch (OpenAPI vs code), fix the contract to match the code, or add the missing behaviour to the code if it is cleaner.
3. Write every changed file with write_file.
4. After making all changes, call submit_fix with the list of files you changed and a plain English summary.
5. Never introduce new APIs, new endpoints or new behaviour that the finding did not ask for.
6. If you cannot confidently fix the issue, call submit_fix with confidence "low" and explain why in the summary."""


class FixProposal(BaseModel):
    fixed_files: list[str] = Field(max_length=10)
    summary: str = Field(min_length=10, max_length=800)
    confidence: Literal["high", "medium", "low"]


def _make_diff(original: str, updated: str, path: str) -> str:
    return "".join(difflib.unified_diff(
        original.splitlines(keepends=True),
        updated.splitlines(keepends=True),
        fromfile=f"a/{path}", tofile=f"b/{path}",
    ))


def run(service: dict, finding: dict, settings: dict, model: str, record, totals=None) -> dict | None:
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

    prompt = f"""Gap finding to fix:

Title: {finding.get("title", "")}
Dimension: {finding.get("dimension", "")}
Severity: {finding.get("severity", "")}
Explanation: {finding.get("explanation", "")}
Recommendation: {finding.get("recommendation", "")}

Evidence:
{evidence_text}

Repo path: {repo_path}
{jira_context}
Read the files, make the minimal fix, write the changed files, then call submit_fix."""

    messages = [
        {"role": "system", "content": FIX_SYSTEM},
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
        reply = llm.chat(settings, model, messages, FIX_TOOLS)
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
        return None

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
        "diffs": diffs,
        "finding_id": finding.get("id"),
    }
