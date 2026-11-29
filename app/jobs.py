"""Runs the agents in the background, and the single route into gap analysis.

Every question about a gap, from an assessment or from a failed coding task, comes
through here. Known problems go straight to scripts. Only unknown ones reach the agent.
"""
import threading
from pathlib import Path

from . import agents, checks, fix_agent, kg, llm, ollama, probe, rag, sandbox, simulation, store

ANALYSIS_REPLY_TOKENS = 5000

_thread = None
_lock = threading.Lock()


class JobError(RuntimeError):
    pass


def busy():
    return _thread is not None and _thread.is_alive()


def wait(timeout=30):
    if _thread:
        _thread.join(timeout)


def llm_status():
    settings = store.get_settings()
    provider = settings.get("provider", "ollama")
    status = llm.provider_status(settings)
    result = {**status, "settings": settings, "sandbox": sandbox.available(), "running": busy(),
              "providers": {k: v["models"] for k, v in llm.PROVIDERS.items()},
              "provider_labels": {k: v["label"] for k, v in llm.PROVIDERS.items()},
              "rate_limits": llm.RATE_LIMITS,
              "model_profiles": llm.MODEL_PROFILE}
    if provider == "ollama":
        usable = [m["name"] for m in status["models"] if m.get("usable")]
        result["settings"] = _resolved_ollama(settings, usable)
    return result


def _resolved_ollama(settings, usable):
    chosen = dict(settings)
    chosen.setdefault("allowed_models", [])
    if not chosen["allowed_models"]:
        chosen["allowed_models"] = usable
    return chosen


def live_settings():
    settings = store.get_settings()
    provider = settings.get("provider", "ollama")
    if provider == "ollama":
        try:
            models = ollama.installed_models(settings.get("base_url", "http://localhost:11434"))
        except ollama.OllamaError as e:
            raise JobError(str(e))
        usable = [m["name"] for m in models if m["usable"]]
        s = _resolved_ollama(settings, usable)
        if not s["allowed_models"]:
            raise JobError("No installed Ollama model can call tools.")
        s["gap_model"] = llm.route_model(s, "gap")
        s["coding_model"] = llm.route_model(s, "coding")
        s["thinking_models"] = sorted(m["name"] for m in models if "thinking" in (m.get("capabilities") or []))
        return s
    status = llm.provider_status(settings)
    if not status["connected"]:
        raise JobError(status["error"])
    gap_model = llm.route_model(settings, "gap")
    coding_model = llm.route_model(settings, "coding")
    if not gap_model:
        raise JobError("No models available. Enable at least one model in Settings.")
    return {**settings, "gap_model": gap_model, "coding_model": coding_model, "thinking_models": []}


def _settings_for(settings, kind, model):
    if model not in settings.get("thinking_models", []):
        return {**settings, "think": None}
    if kind == "coding":
        return {**settings, "think": False}
    return {**settings, "think": True, "num_predict": max(settings["num_predict"], ANALYSIS_REPLY_TOKENS)}


def start(service, kind, source_run_id=None):
    if store.get_settings()["mode"] == "simulated":
        return start_simulated(service, kind, source_run_id)
    return start_real(service, kind, source_run_id)


def start_simulated(service, kind, source_run_id):
    global _thread
    with _lock:
        if busy():
            raise JobError("An agent is already running.")
        if not simulation.available(service):
            raise JobError("This service has no simulated data.")
        reason = simulation.blocked_reason(service, kind)
        if reason:
            raise JobError(reason)
        title = TITLES[kind](service)
        run_id = store.create_agent_run(service["id"], kind, title, simulation.MODEL)
        _thread = threading.Thread(target=_run, args=(service, kind, run_id, {}, None, simulation.RUNNERS), daemon=True)
        _thread.start()
        return run_id


def start_real(service, kind, source_run_id):
    global _thread
    with _lock:
        if busy():
            raise JobError("An agent is already running.")
        settings = live_settings()
        if kind == "coding" and not sandbox.available():
            raise JobError("The sandbox is unavailable, so model-written code cannot run.")
        if kind == "coding" and not store.coding_task(service["id"]):
            raise JobError("This service has no coding task.")
        if kind == "gap" and not service["checks"]:
            raise JobError("Run the readiness checks first.")
        if kind == "fix":
            open_findings = [f for f in store.list_findings(service_id=service["id"])
                             if f.get("source") == "agent" and f.get("status") not in ("verified",)]
            if not open_findings:
                raise JobError("No open agent findings to fix. Run a gap analysis first.")
        source = store.get_agent_run(source_run_id) if source_run_id else None
        if kind == "diagnose" and (source is None or source["kind"] != "coding" or source["service_id"] != service["id"]):
            raise JobError("Choose a coding run to diagnose.")
        model = settings["coding_model"] if kind == "coding" else settings["gap_model"]
        settings = _settings_for(settings, kind, model)
        run_id = store.create_agent_run(service["id"], kind, TITLES[kind](service), model, source_run_id)
        _thread = threading.Thread(target=_run, args=(service, kind, run_id, settings, source, RUNNERS), daemon=True)
        _thread.start()
        return run_id


def _run(service, kind, run_id, settings, source, runners):
    trace = []
    totals: dict = {"prompt_tokens": 0, "completion_tokens": 0}

    def record(entry):
        trace.append(entry)
        store.save_trace(run_id, trace)

    try:
        status, result = runners[kind](service, run_id, settings, source, record, totals)
        model = (store.get_agent_run(run_id) or {}).get("model") or ""
        cost = llm.simulated_cost(model, totals["prompt_tokens"], totals["completion_tokens"])
        store.finish_agent_run(run_id, status, result,
                               prompt_tokens=totals["prompt_tokens"],
                               completion_tokens=totals["completion_tokens"],
                               cost_usd=cost)
    except (ollama.OllamaError, llm.LLMError, sandbox.SandboxError, OSError) as error:
        store.finish_agent_run(run_id, "error", error=str(error))
    except Exception as error:  # A crashed run must never be left looking like it is still running.
        store.finish_agent_run(run_id, "error", error=f"Unexpected failure: {error}")


def _existing(service):
    open_rows = [f for f in store.list_findings(service_id=service["id"]) if f["status"] != "verified"]
    return open_rows, "\n".join(f"#{f['id']}: {f['title']}" for f in open_rows) or "None."


def run_gap(service, run_id, settings, _source, record, totals=None):
    # Index the repo for RAG + KG before the agent starts reading files.
    rag.index_service(service["id"], service["path"])
    kg.index_service(service["id"], service["path"])
    failed = "\n".join(f"- {c['title']}" for c in service["checks"] if not c["passed"]) or "None."
    open_rows, listing = _existing(service)
    prompt = (f"Service: {service['name']}, owned by {service['team']}.\n"
              f"Script checks that already failed, which you must not repeat:\n{failed}\n"
              f"Existing findings:\n{listing}\n"
              "Look for documentation or an API contract that exists but is wrong, misleading or contradicts the code. "
              "Compare README.md and any API contract with the source files.")
    report = agents.gap_analysis(settings, service["path"], prompt, {f["id"] for f in open_rows}, record,
                                  totals=totals, service_id=service["id"])
    if report is None:
        return "failed", {"outcomes": [], "note": "The agent stopped without submitting a valid report."}
    outcomes = [store.record_agent_finding(service, p.model_dump(), run_id) for p in report.findings]
    return "completed", {"outcomes": outcomes}


def run_recheck(service, _run_id, settings, _source, record, totals=None):
    """Quotes still in place settle the answer with no model call. A changed file goes to the agent."""
    outcomes = []
    workspace = sandbox.Workspace(service["path"])
    rows = [f for f in store.list_findings(service_id=service["id"]) if f["source"] != "script" and f["status"] != "verified"]
    for finding in rows:
        cited = [e for e in finding["evidence"] if e.get("kind") == "citation"]
        unchanged = cited and all(workspace.quote_in_file(e["ref"], e["detail"].strip('“”"')) for e in cited)
        if unchanged:
            store.resolve_agent_finding(finding["id"], False, "The cited text has not changed.")
            outcomes.append({"id": finding["id"], "title": finding["title"], "action": "still_present", "by": "script"})
            continue
        answer = agents.recheck(settings, service["path"], finding, record, totals=totals)
        resolved_now = bool(answer and answer.status == "resolved")
        reason = answer.reason if answer else "The agent could not confirm the fix."
        store.resolve_agent_finding(finding["id"], resolved_now, reason)
        outcomes.append({"id": finding["id"], "title": finding["title"], "by": "agent", "reason": reason,
                         "action": "resolved" if resolved_now else "still_present"})
    return "completed", {"outcomes": outcomes}


def run_coding(service, _run_id, settings, _source, record, totals=None):
    task = store.coding_task(service["id"])
    acceptance = Path(store.SAMPLES) / "coding_tasks" / service["id"] / "acceptance"
    verdict = agents.coding_task(settings, service["path"], task, acceptance, record, totals=totals)
    return ("passed" if verdict["passed"] else "failed"), {"task": task, **verdict}


def run_diagnose(service, run_id, settings, source, record, totals=None):
    verdict = source["result"]
    output = verdict.get("test_output", "")
    check_id, dimension = probe.classify_output(output)
    if check_id:
        check = checks.CHECK_INDEX[check_id]
        passed, _evidence = check[4](checks.Repo(service["path"]))
        record({"step": 1, "tool": "run_check", "args": {"check_id": check_id}, "result": f"passed: {passed}"})
        outcome = store.add_failure_evidence(service, check_id, check[3], dimension, "blocker", check[5],
                                             f"Coding run {source['id']} failed with a known pattern.", output)
        return "completed", {"route": "script", "outcomes": [outcome]}
    open_rows, listing = _existing(service)
    steps = [f"{e.get('tool')}: {str(e.get('result') or e.get('note'))[:300]}" for e in source["trace"]][-10:]
    self_report = verdict.get("self_report")
    prompt = (f"A coding agent failed this task: {verdict.get('task', {}).get('description')}\n"
              f"Files it changed: {', '.join(verdict.get('changed_files', [])) or 'none'}\n"
              f"Its own report: {self_report}\nFinal test output:\n{output[-1800:]}\n"
              f"Last steps:\n" + "\n".join(steps) + f"\n\nExisting findings:\n{listing}\n"
              "Find the root cause in the repository. If an existing finding explains it, set existing_finding_id. "
              "If it was only the agent's own mistake and nothing in the repository contributed, return no findings.")
    report = agents.gap_analysis(settings, service["path"], prompt, {f["id"] for f in open_rows}, record, totals=totals)
    if report is None:
        return "failed", {"route": "agent", "outcomes": [], "note": "The agent stopped without submitting a valid report."}
    outcomes = [store.record_agent_finding(service, p.model_dump(), run_id) for p in report.findings]
    return "completed", {"route": "agent", "outcomes": outcomes}


def run_fix(service, run_id, settings, source, record, totals=None):
    """Run the fix agent against one finding from a gap run."""
    if source is None:
        return "failed", {"note": "run_fix requires a source gap run."}
    findings = store.list_findings(service_id=service["id"])
    # Pick the first open finding; in a real flow the caller would pass a finding_id.
    open_findings = [f for f in findings if f["status"] not in ("verified",) and f.get("source") == "agent"]
    if not open_findings:
        return "completed", {"note": "No open agent findings to fix.", "outcomes": []}
    model = settings.get("gap_model", settings.get("coding_model", ""))
    outcomes = []
    for finding in open_findings[:3]:  # cap at 3 findings per run
        result = fix_agent.run(service, finding, settings, model, record, totals=totals)
        if result:
            outcomes.append({
                "finding_id": finding["id"],
                "finding_title": finding["title"],
                "fixed_files": result["fixed_files"],
                "summary": result["summary"],
                "confidence": result["confidence"],
                "diffs": result["diffs"],
            })
        else:
            outcomes.append({
                "finding_id": finding["id"],
                "finding_title": finding["title"],
                "error": "Fix agent did not produce a result.",
            })
    return "completed", {"outcomes": outcomes}


RUNNERS = {"gap": run_gap, "recheck": run_recheck, "coding": run_coding, "diagnose": run_diagnose, "fix": run_fix}
TITLES = {
    "gap": lambda s: f"Contextual review of {s['name']}",
    "recheck": lambda s: f"Recheck contextual findings on {s['name']}",
    "coding": lambda s: store.coding_task(s["id"])["title"] if store.coding_task(s["id"]) else "Coding task",
    "diagnose": lambda s: f"Diagnose a coding failure on {s['name']}",
    "fix": lambda s: f"Fix agent run on {s['name']}",
}
