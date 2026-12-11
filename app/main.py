import re
import subprocess
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import eval as eval_mod
from . import jobs, jira_client, llm, ollama, sandbox, store
from .checks import DIMENSIONS

STATIC = Path(__file__).resolve().parent.parent / "static"
ALLOWED_HOSTS = ["localhost", "127.0.0.1"]
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@asynccontextmanager
async def lifespan(_app):
    # Load .env if present — keeps secrets out of env for local dev
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                import os as _os
                _os.environ.setdefault(k.strip(), v.strip())
    store.seed_if_empty()
    yield


app = FastAPI(title="AgentReady", lifespan=lifespan)


@app.middleware("http")
async def reject_cross_site_writes(request: Request, call_next):
    """A browser cannot send a JSON content type cross-site without a preflight, which this app never allows."""
    if request.method not in SAFE_METHODS and request.url.path.startswith("/api/"):
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail": "Cross-site requests are not allowed"}, status_code=403)
        if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
            return JSONResponse({"detail": "Requests must use application/json"}, status_code=415)
    return await call_next(request)


app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)


class ServiceIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    team: str = Field(min_length=1, max_length=80)
    path: str = Field(min_length=1, max_length=1024)  # local path OR GitHub URL


def _resolve_service_path(name: str, raw: str) -> tuple[Path, str | None]:
    """Return (local_path, github_url). Clones GitHub URLs automatically."""
    raw = raw.strip()
    if raw.startswith(("https://github.com/", "http://github.com/", "git@github.com:")):
        github_url = raw if raw.startswith("https://") or raw.startswith("http://") else raw
        # Normalise to https
        if raw.startswith("git@github.com:"):
            github_url = "https://github.com/" + raw[len("git@github.com:"):].removesuffix(".git")
        elif not github_url.endswith(".git"):
            github_url = github_url.rstrip("/")
        clone_base = Path.home() / ".agentready" / "repos"
        clone_base.mkdir(parents=True, exist_ok=True)
        service_id = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
        dest = clone_base / service_id
        if dest.exists():
            # Pull instead of re-clone
            try:
                subprocess.run(["git", "-C", str(dest), "pull", "--ff-only", "-q"], timeout=60, check=False)
            except Exception:
                pass
        else:
            result = subprocess.run(
                ["git", "clone", "--depth", "1", "-q", github_url, str(dest)],
                capture_output=True, text=True, timeout=120,
            )
            if result.returncode != 0:
                raise ValueError(f"git clone failed: {result.stderr.strip()[:300]}")
        return dest, github_url
    # Local path
    p = Path(raw).expanduser().resolve()
    return p, None


class TransitionIn(BaseModel):
    action: Literal["start", "submit", "assign"]
    team: str | None = Field(default=None, max_length=80)


class DecideIn(BaseModel):
    choice: str | None = Field(default=None, max_length=1000)
    wont_fix: bool = False
    done: bool = False  # human manually fixed a cant_fix item


class TraceEvent(BaseModel):
    step: int
    action: str = Field(max_length=2000)
    output: str = Field(max_length=5000)


class TraceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_id: str = Field(min_length=1, max_length=120)
    service: str
    agent: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=200)
    outcome: Literal["failed", "completed"]
    events: list[TraceEvent] = Field(min_length=1, max_length=500)


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["simulated", "real"] = "real"
    provider: str = Field(default="nvidia", max_length=20)
    api_key: str = Field(default="", max_length=300)
    aws_region: str = Field(default="us-east-1", max_length=50)
    base_url: str = Field(default="http://localhost:11434", max_length=200)
    allowed_models: list[str] = Field(default_factory=list)
    timeout_s: int = Field(default=300, ge=10, le=600)
    run_budget_s: int = Field(default=1200, ge=30, le=3600)
    num_ctx: int = Field(default=12288, ge=2048, le=65536)
    num_predict: int = Field(default=1500, ge=128, le=8192)
    gap_max_steps: int = Field(default=30, ge=1, le=60)
    coding_max_steps: int = Field(default=14, ge=1, le=40)
    test_timeout_s: int = Field(default=30, ge=5, le=120)


class AgentRunIn(BaseModel):
    kind: Literal["gap", "recheck", "coding", "diagnose", "fix"]
    source_run_id: int | None = None
    task: dict | None = None  # Optional custom Jira story to use as the coding task
    finding_ids: list[int] | None = None  # For fix runs: only fix these findings (None = all open)
    fix_instructions: dict[str, str] | None = None  # finding_id → human override instruction


def _require_service(service_id):
    detail = store.service_detail(service_id)
    if detail is None:
        raise HTTPException(404, "Service not found")
    return detail


@app.get("/api/overview")
def get_overview():
    return store.overview()


@app.get("/api/metrics")
def get_metrics():
    return store.get_metrics()


@app.get("/api/eval/{service_id}")
def get_eval(service_id: str):
    _require_service(service_id)
    findings = store.list_findings(service_id=service_id)
    result = eval_mod.eval_from_findings(service_id, findings)
    return {
        "service_id": result.service_id,
        "ground_truth_count": len(result.ground_truth),
        "agent_findings_count": len(result.agent_findings),
        "true_positives": len(result.found),
        "false_negatives": len(result.missed),
        "false_positives": len(result.hallucinated),
        "recall": result.recall,
        "precision": result.precision,
        "f1": result.f1,
        "missed_gaps": [{"id": g["id"], "title": g["title"]} for g in result.missed],
        "hallucinated_findings": [{"title": f.get("title", "")} for f in result.hallucinated],
    }


@app.get("/api/eval")
def get_eval_all():
    services = store.list_services()
    results = []
    for svc in services:
        sid = svc["id"]
        findings = store.list_findings(service_id=sid)
        try:
            r = eval_mod.eval_from_findings(sid, findings)
            results.append({
                "service_id": sid,
                "recall": r.recall,
                "precision": r.precision,
                "f1": r.f1,
                "true_positives": len(r.found),
                "false_negatives": len(r.missed),
                "false_positives": len(r.hallucinated),
            })
        except Exception:
            pass
    return results


@app.get("/api/evals")
def get_evals():
    """Performance history for all agent run types, for the Evals page."""
    def _run_row(r):
        duration_s = None
        if r.get("started_at") and r.get("finished_at"):
            try:
                from datetime import datetime
                start = datetime.fromisoformat(r["started_at"])
                end = datetime.fromisoformat(r["finished_at"])
                duration_s = round((end - start).total_seconds(), 1)
            except Exception:
                pass
        return {
            "id": r["id"],
            "service_id": r["service_id"],
            "service_name": r.get("service_name", r["service_id"]),
            "kind": r["kind"],
            "status": r["status"],
            "model": r.get("model") or "",
            "system_prompt_hash": r.get("system_prompt_hash"),
            "started_at": r["started_at"],
            "finished_at": r.get("finished_at"),
            "duration_s": duration_s,
            "prompt_tokens": r.get("prompt_tokens", 0),
            "completion_tokens": r.get("completion_tokens", 0),
            "cost_usd": r.get("cost_usd", 0.0),
            "trace_url": r.get("trace_url"),
            # Gap eval fields (null for non-gap runs or services without ground truth)
            "eval_precision": r.get("eval_precision"),
            "eval_recall": r.get("eval_recall"),
            "eval_f1": r.get("eval_f1"),
            "eval_tp": r.get("eval_tp"),
            "eval_fp": r.get("eval_fp"),
            "eval_fn": r.get("eval_fn"),
            "eval_gt_count": r.get("eval_gt_count"),
            # Result summary fields extracted per kind
            "result_summary": _summarise_result(r),
        }

    def _summarise_result(r):
        result = r.get("result") or {}
        kind = r["kind"]
        if kind == "gap":
            outcomes = result.get("outcomes", [])
            created = sum(1 for o in outcomes if o.get("action") == "created")
            updated = sum(1 for o in outcomes if o.get("action") == "updated")
            scored = created + updated  # all findings the agent produced (created or updated)
            return {"findings_created": created, "findings_updated": updated, "findings_scored": scored, "total": len(outcomes)}
        if kind == "fix":
            outcomes = result.get("outcomes", [])
            fixed = sum(1 for o in outcomes if o.get("fixed_files") and not o.get("error"))
            needs_decision = sum(1 for o in outcomes if o.get("needs_decision"))
            cant_fix = sum(1 for o in outcomes if o.get("cant_fix"))
            errors = sum(1 for o in outcomes if o.get("error") and not o.get("fixed_files"))
            return {
                "attempted": len(outcomes),
                "succeeded": fixed,
                "fixed": fixed,
                "needs_decision": needs_decision,
                "cant_fix": cant_fix,
                "errors": errors,
            }
        if kind == "coding":
            checks = result.get("checks") or []
            checks_passed = sum(1 for c in checks if c.get("passed"))
            task = result.get("task") or {}
            return {
                "passed": result.get("passed"),
                "tests_ran": result.get("tests_ran"),
                "checks_passed": checks_passed,
                "checks_total": len(checks),
                "files_changed": len(result.get("changed_files") or []),
                "task_id": task.get("id"),
                "task_title": task.get("title"),
                "test_output_tail": (result.get("test_output") or "")[-300:],
            }
        if kind == "recheck":
            outcomes = result.get("outcomes", [])
            resolved = sum(1 for o in outcomes if o.get("action") == "resolved")
            scored = sum(1 for o in outcomes if o.get("action") in ("created", "updated"))
            return {"checked": len(outcomes), "resolved": resolved, "findings_scored": scored}
        return {}

    all_runs = store.list_all_agent_runs()
    rows = [_run_row(r) for r in all_runs]
    gap = [r for r in rows if r["kind"] == "gap"]
    fix = [r for r in rows if r["kind"] == "fix"]
    coding = [r for r in rows if r["kind"] == "coding"]
    recheck = [r for r in rows if r["kind"] == "recheck"]
    return {"gap": gap, "fix": fix, "coding": coding, "recheck": recheck}


@app.get("/api/model-registry")
def get_model_registry():
    return store.list_model_registry()


@app.get("/api/dimensions")
def get_dimensions():
    return [{"key": k, "label": v} for k, v in DIMENSIONS]


@app.get("/api/services")
def get_services():
    return store.list_services()


@app.post("/api/services", status_code=201)
def create_service(body: ServiceIn):
    service_id = re.sub(r"[^a-z0-9-]+", "-", body.name.lower()).strip("-")
    if not service_id:
        raise HTTPException(422, "Service name needs at least one letter or number")
    if store.service_detail(service_id):
        raise HTTPException(409, "A service with that name already exists")
    try:
        path, github_url = _resolve_service_path(body.name, body.path)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if not path.is_dir():
        raise HTTPException(422, "Path is not a directory on this machine")
    if not path.is_relative_to(Path.home()):
        raise HTTPException(422, "Path must be inside your home directory")
    store.register_service(service_id, body.name, body.team, path, "registered", github_url=github_url)
    return store.service_detail(service_id)


@app.get("/api/services/{service_id}")
def get_service(service_id: str):
    return _require_service(service_id)


@app.post("/api/services/{service_id}/assess")
def assess_service(service_id: str):
    """Script-only quick assess — returns score immediately, no agents."""
    service = _require_service(service_id)
    _assessment_id, new_finding_ids = store.assess(service_id, "reassessment")
    jobs.jira_create_script_stories(service, new_finding_ids)
    return store.service_detail(service_id)


@app.post("/api/services/{service_id}/pipeline", status_code=202)
def start_pipeline(service_id: str):
    """Start the full pipeline: script assess → gap → fix (auto), pausing for human input.

    Returns immediately with the gap run_id. Poll GET /api/agent-runs/{run_id} for progress.
    After the pipeline pauses (needs_decision or cant_fix findings), the human reviews them
    via POST /api/findings/{id}/decide, then calls this endpoint again to continue.
    """
    service = _require_service(service_id)
    try:
        run_id = jobs.start_pipeline(service)
    except jobs.JobError as e:
        raise HTTPException(409, str(e))
    return {"run_id": run_id, "status": "started"}


@app.get("/api/services/{service_id}/pipeline/status")
def pipeline_status(service_id: str):
    """Returns the current pipeline state for the service.

    phase:
      idle          — no pipeline has run yet
      running       — gap or fix agent is currently running
      needs_input   — paused; human must act on needs_decision/cant_fix findings
      complete      — all findings resolved (or max rounds hit with nothing left to fix)
    """
    _require_service(service_id)
    detail = store.service_detail(service_id)
    findings = store.list_findings(service_id=service_id)
    needs_decision = [f for f in findings if f["status"] == "needs_decision"]
    cant_fix = [f for f in findings if f["status"] == "cant_fix"]
    open_f = [f for f in findings if f["status"] == "open"]

    if jobs.busy():
        phase = "running"
    elif needs_decision or cant_fix:
        phase = "needs_input"
    elif not open_f:
        phase = "complete"
    else:
        phase = "idle"

    return {
        "phase": phase,
        "score": detail.get("score"),
        "open": len(open_f),
        "needs_decision": [{"id": f["id"], "title": f["title"], "suggestion": f.get("decision_suggestion")}
                           for f in needs_decision],
        "cant_fix": [{"id": f["id"], "title": f["title"], "instructions": f.get("decision_suggestion")}
                     for f in cant_fix],
        "agent_running": jobs.busy(),
    }


@app.post("/api/services/{service_id}/fixes/{fix_id}/apply")
def apply_fix(service_id: str, fix_id: str):
    fix = store.apply_fix(service_id, fix_id)
    if fix is None:
        raise HTTPException(404, "Fix not found")
    return store.service_detail(service_id)


@app.get("/api/llm")
def get_llm():
    return jobs.llm_status()


@app.get("/api/jira")
def get_jira():
    return jira_client.status()


@app.get("/api/jira/stories")
def get_jira_stories(service_id: str | None = None, status: str | None = None):
    try:
        return jira_client.get_stories(status=status, service_id=service_id)
    except jira_client.JiraError as e:
        raise HTTPException(503, str(e))


@app.get("/api/jira/stories/{issue_key}")
def get_jira_story(issue_key: str):
    try:
        story = jira_client.get_story(issue_key)
        creds = jira_client._creds()
        story["url"] = f"{creds['url']}/browse/{issue_key}"
        try:
            comments_data = jira_client._req("GET", f"/issue/{issue_key}/comment?maxResults=5&orderBy=-created")
            story["comments"] = [
                {
                    "text": jira_client._extract_text(c.get("body", {})),
                    "author": (c.get("author") or {}).get("displayName", ""),
                    "created": c.get("created", ""),
                }
                for c in comments_data.get("comments", [])
                if jira_client._extract_text(c.get("body", {}))
            ]
        except jira_client.JiraError:
            story["comments"] = []
        return story
    except jira_client.JiraError as e:
        raise HTTPException(503, str(e))


@app.post("/api/jira/stories/{issue_key}/link")
def link_story_to_service(issue_key: str, service_id: str):
    try:
        jira_client.link_service(issue_key, service_id)
        return {"ok": True}
    except jira_client.JiraError as e:
        raise HTTPException(503, str(e))


@app.get("/api/ollama")  # backward compat
def get_ollama():
    return jobs.llm_status()


class KeyIn(BaseModel):
    provider: Literal["nvidia", "groq", "langsmith"]
    key: str


_KEY_KEYCHAIN = {
    "nvidia":    ("agentready-nvidia",    "nvidia"),
    "groq":      ("agentready-groq",      "groq"),
    "langsmith": ("agentready-langsmith", "langsmith"),
}

_KEY_ENV = {
    "nvidia":    "NVIDIA_API_KEY",
    "groq":      "GROQ_API_KEY",
    "langsmith": "LANGSMITH_API_KEY",
}


@app.post("/api/keys", status_code=204)
def save_key(body: KeyIn):
    """Store a provider API key — Keychain on macOS, .env fallback everywhere."""
    import os, sys, platform
    key = body.key.strip()
    if not key:
        raise HTTPException(422, "Key must not be empty.")
    service, account = _KEY_KEYCHAIN[body.provider]
    saved = False
    if sys.platform == "darwin":
        try:
            subprocess.run(
                ["security", "add-generic-password", "-U", "-a", account, "-s", service, "-w", key],
                check=True, capture_output=True, timeout=10,
            )
            saved = True
        except Exception:
            pass
    elif sys.platform == "win32":
        try:
            import ctypes, ctypes.wintypes
            target = service.encode("utf-16-le") + b"\x00\x00"
            cred = key.encode("utf-16-le")
            CRED = ctypes.Structure  # simplified — use keyring lib if available
            subprocess.run(
                ["cmdkey", f"/generic:{service}", f"/user:{account}", f"/pass:{key}"],
                check=True, capture_output=True, timeout=10,
            )
            saved = True
        except Exception:
            pass
    if not saved:
        # Fallback: write to .env
        env_path = Path(__file__).resolve().parent.parent / ".env"
        env_var = _KEY_ENV[body.provider]
        lines = env_path.read_text().splitlines() if env_path.exists() else []
        updated = [l for l in lines if not l.startswith(f"{env_var}=")]
        updated.append(f"{env_var}={key}")
        env_path.write_text("\n".join(updated) + "\n")
    # Reload into env so the running process picks it up immediately
    os.environ[_KEY_ENV[body.provider]] = key


@app.put("/api/settings")
def put_settings(body: SettingsIn):
    if body.provider == "ollama" and not ollama.is_local(body.base_url):
        raise HTTPException(422, "Ollama must run on this machine, so source code never leaves it.")
    store.save_settings(body.model_dump())
    return jobs.llm_status()


@app.post("/api/services/{service_id}/agent-runs", status_code=202)
def start_agent_run(service_id: str, body: AgentRunIn):
    service = _require_service(service_id)
    if service["kind"] != "sample" and body.kind == "coding":
        raise HTTPException(422, "AgentReady only runs code in bundled sample repositories.")
    try:
        fix_instructions = {int(k): v for k, v in body.fix_instructions.items()} if body.fix_instructions else None
        return {"id": jobs.start(service, body.kind, body.source_run_id, task=body.task, finding_ids=body.finding_ids, fix_instructions=fix_instructions)}
    except (jobs.JobError, sandbox.SandboxError, ollama.OllamaError) as error:
        raise HTTPException(409, str(error)) from error


@app.get("/api/agent-runs/{run_id}")
def get_agent_run(run_id: int):
    run = store.get_agent_run(run_id)
    if run is None:
        raise HTTPException(404, "Run not found")
    return run


@app.get("/api/findings")
def get_findings():
    return store.list_findings()


@app.post("/api/findings/{finding_id}/transition")
def transition(finding_id: int, body: TransitionIn):
    if body.action == "assign" and not body.team:
        raise HTTPException(422, "Assigning needs a team")
    try:
        result = store.transition_finding(finding_id, body.action, body.team)
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    if result is None:
        raise HTTPException(404, "Finding not found")
    return {"ok": True}


@app.post("/api/findings/{finding_id}/decide")
def decide(finding_id: int, body: DecideIn):
    """Record a human decision on a needs_decision or cant_fix finding.
    - choice='...'   → pick an option; fix agent will execute it on the next run
    - done=true      → human manually resolved a cant_fix item; marks it verified
    - wont_fix=true  → permanently skip this finding"""
    if not body.choice and not body.wont_fix and not body.done:
        raise HTTPException(422, "Provide choice, done=true, or wont_fix=true")
    result = store.record_decision(finding_id, body.choice, body.wont_fix, body.done)
    if result is None:
        raise HTTPException(404, "Finding not found")
    return {"ok": True, "wont_fix": body.wont_fix, "done": body.done}


@app.get("/api/traces")
def get_traces():
    return store.list_traces()


@app.post("/api/traces", status_code=201)
def post_trace(body: TraceIn):
    _require_service(body.service)
    # Uploads cannot be verified, so a client never gets to call its own trace Measured.
    return store.ingest_trace({**body.model_dump(), "provenance": "simulated"})


@app.post("/api/demo/reset")
def demo_reset():
    if jobs.busy():
        raise HTTPException(409, "An agent is running. Wait for it to finish.")
    store.reset()
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/demo")
def demo():
    return FileResponse(STATIC / "demo.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
