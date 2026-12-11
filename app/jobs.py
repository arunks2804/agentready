"""Runs the agents in the background, and the single route into gap analysis.

Every question about a gap, from an assessment or from a failed coding task, comes
through here. Known problems go straight to scripts. Only unknown ones reach the agent.
"""
import hashlib
import subprocess
import threading
from pathlib import Path

from . import agents, checks, eval as eval_mod, fix_agent, model_config, gap_graph, jira_client, kg, langsmith_tracer, llm, ollama, probe, rag, sandbox, simulation, store
from .agents import GAP_SYSTEM, CODING_SYSTEM
from .fix_agent import FIX_SYSTEM

def config_hash(kind: str, settings: dict) -> str:
    """Version id of the configuration these settings run with (see model_config)."""
    return model_config.config_hash(model_config.build_config(kind, settings))


# The router picks a model version per agent type; recheck and diagnose reuse
# the gap agent's LLM but keep their own prompts, so they run its current config.
VERSIONED_KINDS = ("gap", "fix", "coding")


def _route(settings):
    """Pick a model version (LLM + configuration) for each agent type."""
    out = {}
    for kind in VERSIONED_KINDS:
        version = llm.route_version(settings, kind)
        out[f"{kind}_version"] = version
        out[f"{kind}_model"] = version["model"] if version else ""
    return out


def _run_settings(settings, kind, model):
    """Settings for one run: the routed version's exact config for this LLM."""
    version = settings.get(f"{kind}_version") if kind in VERSIONED_KINDS else None
    return model_config.apply_version(settings, kind, version, model)


ANALYSIS_REPLY_TOKENS = model_config.ANALYSIS_REPLY_TOKENS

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
    if provider == "ollama":
        usable = [m["name"] for m in status["models"] if m.get("usable")]
        resolved = _resolved_ollama(settings, usable)
    else:
        resolved = settings
    routed = _route(resolved)
    return {**status, "settings": resolved, "sandbox": sandbox.available(), "running": busy(),
            "providers": {k: v["models"] for k, v in llm.PROVIDERS.items()},
            "provider_labels": {k: v["label"] for k, v in llm.PROVIDERS.items()},
            "rate_limits": llm.RATE_LIMITS,
            "model_profiles": llm.MODEL_PROFILE,
            "gap_model": routed["gap_model"],
            "fix_model": routed["fix_model"],
            "coding_model": routed["coding_model"],
            "versions": {k: (routed[f"{k}_version"] or {}).get("config_hash") for k in VERSIONED_KINDS}}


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
        s["thinking_models"] = sorted(m["name"] for m in models if "thinking" in (m.get("capabilities") or []))
        return {**s, **_route(s)}
    status = llm.provider_status(settings)
    if not status["connected"]:
        raise JobError(status["error"])
    s = {**settings, "thinking_models": []}
    routed = _route(s)
    if not routed["gap_model"]:
        raise JobError("No models available. Enable at least one model in Settings.")
    return {**s, **routed}


_settings_for = model_config.settings_for


def start(service, kind, source_run_id=None, task=None, finding_ids=None, fix_instructions=None):
    if store.get_settings()["mode"] == "simulated":
        return start_simulated(service, kind, source_run_id)
    return start_real(service, kind, source_run_id, task=task, finding_ids=finding_ids, fix_instructions=fix_instructions)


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


def start_real(service, kind, source_run_id, task=None, finding_ids=None, fix_instructions=None):
    global _thread
    with _lock:
        if busy():
            raise JobError("An agent is already running.")
        settings = live_settings()
        if kind == "coding" and not sandbox.available():
            raise JobError("The sandbox is unavailable, so model-written code cannot run.")
        if kind == "coding" and not task and not store.coding_task(service["id"]):
            raise JobError("This service has no coding task.")
        if kind == "gap" and not service["checks"]:
            raise JobError("Run the readiness checks first.")
        if kind == "fix":
            open_findings = [f for f in store.list_findings(service_id=service["id"])
                             if f.get("status") not in ("verified",)]
            if finding_ids is not None:
                open_findings = [f for f in open_findings if f["id"] in finding_ids]
            if not open_findings:
                raise JobError("No open findings to fix. Approve at least one finding first.")
        source = store.get_agent_run(source_run_id) if source_run_id else None
        if kind == "diagnose" and (source is None or source["kind"] != "coding" or source["service_id"] != service["id"]):
            raise JobError("Choose a coding run to diagnose.")
        if kind == "coding":
            model = settings["coding_model"]
        elif kind == "fix":
            model = settings.get("fix_model") or settings["gap_model"]
        else:
            model = settings["gap_model"]
        settings = _run_settings(settings, kind, model)
        title = TITLES[kind](service)
        if kind == "coding" and task:
            title = f"Coding: {task.get('id', '')} {task.get('title', '')}".strip()
        run_id = store.create_agent_run(service["id"], kind, title, model, source_run_id)
        _thread = threading.Thread(target=_run, args=(service, kind, run_id, settings, source, RUNNERS),
                                   kwargs={"task": task, "finding_ids": finding_ids, "fix_instructions": fix_instructions}, daemon=True)
        _thread.start()
        return run_id


def _run(service, kind, run_id, settings, source, runners, task=None, finding_ids=None, fix_instructions=None):
    trace = []
    totals: dict = {"prompt_tokens": 0, "completion_tokens": 0}
    tracer = langsmith_tracer.Tracer(
        name=f"{kind} — {service['name']}",
        inputs={"service": service["name"], "team": service.get("team", ""), "kind": kind,
                "run_id": run_id},
    )

    def record(entry):
        trace.append(entry)
        store.save_trace(run_id, trace)
        tracer.step(entry)

    cfg = model_config.build_config(kind, settings)
    cfg_hash = model_config.config_hash(cfg)
    try:
        runner_kwargs = {"task": task} if kind == "coding" and task else {}
        if kind == "fix" and finding_ids is not None:
            runner_kwargs["finding_ids"] = finding_ids
        if kind == "fix" and fix_instructions:
            runner_kwargs["fix_instructions"] = fix_instructions
        status, result = runners[kind](service, run_id, settings, source, record, totals, **runner_kwargs)
        model = (store.get_agent_run(run_id) or {}).get("model") or ""
        cost = llm.simulated_cost(model, totals["prompt_tokens"], totals["completion_tokens"])
        trace_url = tracer.finish(status, {**totals, "model": model})
        store.finish_agent_run(run_id, status, result,
                               prompt_tokens=totals["prompt_tokens"],
                               completion_tokens=totals["completion_tokens"],
                               cost_usd=cost,
                               trace_url=trace_url,
                               system_prompt_hash=cfg_hash)
        try:
            if kind == "gap" and totals.get("citation_attempts") is not None:
                store.save_hallucination_stats(run_id,
                                               totals.get("hallucination_count", 0),
                                               totals.get("citation_attempts", 0))
            if kind == "gap" and status == "completed":
                findings = store.list_findings(service_id=service["id"])
                er = eval_mod.eval_from_findings(service["id"], findings)
                if er.ground_truth:
                    store.save_eval_scores(run_id, er.precision, er.recall, er.f1,
                                           len(er.found), len(er.hallucinated), len(er.missed), len(er.ground_truth))
                    tracer.log_eval(er.precision, er.recall, er.f1,
                                    len(er.found), len(er.hallucinated), len(er.missed), len(er.ground_truth))
            if model:
                store.upsert_model_registry(model, kind, cfg_hash, cfg)
        except Exception:
            pass  # registry/eval scoring is best-effort; never crash a run
    except (ollama.OllamaError, llm.LLMError, sandbox.SandboxError, OSError) as error:
        err_str = str(error)
        tracer.finish("error", totals, error=err_str)
        store.finish_agent_run(run_id, "error", error=err_str, system_prompt_hash=cfg_hash)
        try:
            model = (store.get_agent_run(run_id) or {}).get("model") or ""
            is_infra_error = any(s in err_str.lower() for s in
                                 ("rate limit", "429", "timed out", "read operation timed out",
                                  "daily request limit", "credits exhausted"))
            if model and not is_infra_error:
                store.upsert_model_registry(model, kind, cfg_hash, cfg)
        except Exception:
            pass
    except Exception as error:  # A crashed run must never be left looking like it is still running.
        import traceback as _tb
        msg = f"Unexpected failure: {error}\n{_tb.format_exc()}"
        tracer.finish("error", totals, error=msg)
        store.finish_agent_run(run_id, "error", error=msg, system_prompt_hash=cfg_hash)
        try:
            model = (store.get_agent_run(run_id) or {}).get("model") or ""
            is_infra_error = any(s in msg.lower() for s in
                                 ("rate limit", "429", "timed out", "read operation timed out",
                                  "daily request limit", "credits exhausted"))
            if model and not is_infra_error:
                store.upsert_model_registry(model, kind, cfg_hash, cfg)
        except Exception:
            pass


def _existing(service):
    open_rows = [f for f in store.list_findings(service_id=service["id"]) if f["status"] != "verified"]
    return open_rows, "\n".join(f"#{f['id']}: {f['title']}" for f in open_rows) or "None."


def _severity_to_jira_priority(severity: str) -> str:
    return {"blocker": "Highest", "high": "High", "medium": "Medium", "low": "Low"}.get(severity, "Medium")


def _jira_create_gap_epic(service: dict, run_id: int) -> str | None:
    """Create a Jira Epic for this gap run. Returns the epic key or None if Jira is unavailable."""
    try:
        import datetime
        date_str = datetime.date.today().isoformat()
        result = jira_client.create_epic(
            summary=f"AgentReady: {service['name']} assessment — {date_str}",
            description=f"Gap analysis run #{run_id} on {service['name']} (owned by {service['team']}).\n\nFindings are created as stories inside this epic.",
            service_id=service["id"],
        )
        return result.get("key")
    except jira_client.JiraError:
        return None


def _jira_create_gap_story(service: dict, finding: dict, epic_key: str | None) -> str | None:
    """Create a Jira Story for one gap finding. Returns the story key or None."""
    try:
        evidence_lines = "\n".join(
            f"  • {e.get('file', '?')}: \"{e.get('quote', '')}\"" for e in finding.get("evidence", [])
        )
        description = (
            f"{finding.get('explanation', '')}\n\n"
            f"Recommendation: {finding.get('recommendation', '')}\n\n"
            f"Evidence:\n{evidence_lines}"
        )
        result = jira_client.create_story(
            summary=f"[AgentReady] {finding['title']}",
            description=description,
            epic_key=epic_key,
            service_id=service["id"],
            labels_extra=[f"severity:{finding.get('severity','medium')}", "gap-finding",
                          f"dimension:{finding.get('dimension','')}"],
        )
        return result.get("key")
    except jira_client.JiraError:
        return None


def jira_create_script_stories(service: dict, new_finding_ids: list) -> None:
    """Create Jira stories for newly created script findings (no epic — script checks are atomic)."""
    if not new_finding_ids:
        return
    for fid in new_finding_ids:
        try:
            finding = store.get_finding(fid)
            if not finding or finding.get("jira_key"):
                continue
            story_key = _jira_create_gap_story(service, finding, epic_key=None)
            if story_key:
                store.set_finding_jira_keys(fid, jira_key=story_key)
        except Exception:
            pass  # Jira is best-effort; never block an assessment


def run_gap(service, run_id, settings, _source, record, totals=None):
    failed = "\n".join(f"- {c['title']}" for c in service["checks"] if not c["passed"]) or "None."
    model = settings.get("gap_model") or llm.route_model(settings, "gap")

    raw_findings, graph_totals = gap_graph.run(
        service_name=service["name"],
        service_team=service["team"],
        service_path=service["path"],
        settings=settings,
        model=model,
        failed_scripts=failed,
        record=record,
    )

    if totals is not None:
        totals["prompt_tokens"] = totals.get("prompt_tokens", 0) + graph_totals.get("prompt_tokens", 0)
        totals["completion_tokens"] = totals.get("completion_tokens", 0) + graph_totals.get("completion_tokens", 0)

    # Convert raw dicts to the shape store.record_agent_finding expects
    _CHECK_DIMENSION = {
        "catalog_quality": "discovery", "codeowners_quality": "discovery",
        "readme_quality": "code_understanding", "architecture_quality": "code_understanding",
        "agent_guide_quality": "code_understanding", "api_spec_quality": "api_context",
        "api_examples_quality": "api_context", "dependency_manifest_quality": "build_environment",
        "setup_completeness": "build_environment", "env_vars_completeness": "build_environment",
        "test_coverage": "testing", "test_command_accuracy": "testing",
        "logging_quality": "debugging", "runbook_quality": "debugging",
        "ci_quality": "delivery", "definition_of_done_quality": "delivery",
        "issue_template_quality": "task_context", "api_drift": "api_context",
        "downstream_dependencies": "code_understanding", "observability": "debugging",
        "subtle_secrets": "security",
    }
    outcomes = []
    for f in raw_findings:
        finding_payload = {
            "check_id": f["check_id"],
            "title": f["title"],
            "dimension": _CHECK_DIMENSION.get(f["check_id"], "code_understanding"),
            "severity": f.get("severity", "medium"),
            "certainty": "likely",
            "explanation": f.get("detail", ""),
            "recommendation": f.get("recommendation", ""),
            "evidence": [{"file": "gap_graph", "quote": f.get("detail", "")[:200]}],
        }
        outcomes.append(store.record_agent_finding(service, finding_payload, run_id))

    # Create Jira Epic + one Story per new finding
    new_findings = [o for o in outcomes if o.get("action") == "created"]
    if new_findings:
        epic_key = _jira_create_gap_epic(service, run_id)
        for outcome in new_findings:
            finding = store.get_finding(outcome["id"])
            if finding:
                story_key = _jira_create_gap_story(service, finding, epic_key)
                if story_key:
                    store.set_finding_jira_keys(finding["id"], jira_key=story_key, jira_epic_key=epic_key)
                    outcome["jira_key"] = story_key
        if epic_key:
            record({"step": 0, "tool": "jira", "note": f"Created Jira Epic {epic_key} with {len(new_findings)} stories."})

    return "completed", {"outcomes": outcomes}


def _jira_transition_safe(jira_key: str | None, status: str, comment: str | None = None) -> None:
    """Transition a Jira ticket, posting an optional comment. Silently ignores Jira errors."""
    if not jira_key:
        return
    try:
        if comment:
            jira_client.add_comment(jira_key, comment)
        jira_client.transition(jira_key, status)
    except jira_client.JiraError:
        pass


def run_recheck(service, _run_id, settings, _source, record, totals=None):
    """Quotes still in place settle the answer with no model call. A changed file goes to the agent."""
    outcomes = []
    workspace = sandbox.Workspace(service["path"])
    rows = [f for f in store.list_findings(service_id=service["id"]) if f["source"] != "script" and f["status"] != "verified"]
    for finding in rows:
        jira_key = finding.get("jira_key")
        # Mark QA underway before we examine the finding
        _jira_transition_safe(jira_key, "QA in Progress", "AgentReady recheck started.")
        cited = [e for e in finding["evidence"] if e.get("kind") == "citation"]
        unchanged = cited and all(workspace.quote_in_file(e["ref"], e["detail"].strip('"“”')) for e in cited)
        if unchanged:
            store.resolve_agent_finding(finding["id"], False, "The cited text has not changed.")
            _jira_transition_safe(jira_key, "In Progress", "AgentReady recheck: cited text still present — gap not yet fixed.")
            outcomes.append({"id": finding["id"], "title": finding["title"], "action": "still_present", "by": "script"})
            continue
        answer = agents.recheck(settings, service["path"], finding, record, totals=totals)
        resolved_now = bool(answer and answer.status == "resolved")
        reason = answer.reason if answer else "The agent could not confirm the fix."
        store.resolve_agent_finding(finding["id"], resolved_now, reason)
        if resolved_now:
            _jira_transition_safe(jira_key, "Accepted", f"Verified closed by AgentReady recheck.\n\n{reason}")
        else:
            _jira_transition_safe(jira_key, "In Progress", f"AgentReady recheck: gap still present.\n\n{reason}")
        outcomes.append({"id": finding["id"], "title": finding["title"], "by": "agent", "reason": reason,
                         "action": "resolved" if resolved_now else "still_present"})
    return "completed", {"outcomes": outcomes}


def run_coding(service, _run_id, settings, _source, record, totals=None, task=None):
    task = task or store.coding_task(service["id"])
    acceptance = Path(store.SAMPLES) / "coding_tasks" / service["id"] / "acceptance"
    verdict = agents.coding_task(settings, service["path"], task, acceptance, record, totals=totals)
    status = "passed" if verdict["passed"] else "failed"
    # On failure, raise a Jira story so gap agent can diagnose it
    if status == "failed":
        try:
            result = jira_client.create_story(
                summary=f"[AgentReady] Coding agent failed: {task.get('title', service['name'])}",
                description=(
                    f"The coding agent could not complete this task on {service['name']}.\n\n"
                    f"Task: {task.get('description', '')}\n\n"
                    f"Test output:\n{verdict.get('test_output', '')[-800:]}"
                ),
                service_id=service["id"],
                labels_extra=["coding-failure"],
            )
            verdict["jira_coding_failure_key"] = result.get("key")
            record({"step": 0, "tool": "jira", "note": f"Coding failure logged as {result.get('key')}."})
        except jira_client.JiraError:
            pass
    return status, {"task": task, **verdict}


def run_diagnose(service, run_id, settings, source, record, totals=None):
    verdict = source["result"]
    output = verdict.get("test_output", "")
    coding_failure_key = verdict.get("jira_coding_failure_key")
    # Transition coding failure ticket to In Progress — diagnosis starting
    _jira_transition_safe(coding_failure_key, "In Progress", "AgentReady is diagnosing this failure.")
    check_id, dimension = probe.classify_output(output)
    if check_id:
        check = checks.CHECK_INDEX[check_id]
        passed, _evidence = check[4](checks.Repo(service["path"]))
        record({"step": 1, "tool": "run_check", "args": {"check_id": check_id}, "result": f"passed: {passed}"})
        outcome = store.add_failure_evidence(service, check_id, check[3], dimension, "blocker", check[5],
                                             f"Coding run {source['id']} failed with a known pattern.", output)
        _jira_transition_safe(coding_failure_key, "In Review",
                              f"Root cause identified via script check. Fix story will be created.")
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
    # Create fix stories for each new finding, linked under the coding failure ticket's epic if any
    new_findings = [o for o in outcomes if o.get("action") == "created"]
    for outcome in new_findings:
        finding = store.get_finding(outcome["id"])
        if finding:
            story_key = _jira_create_gap_story(service, finding, epic_key=None)
            if story_key:
                store.set_finding_jira_keys(finding["id"], jira_key=story_key)
                outcome["jira_key"] = story_key
    if new_findings:
        fix_keys = [o.get("jira_key") for o in new_findings if o.get("jira_key")]
        comment = f"Root cause diagnosed. Fix {'stories' if len(fix_keys) > 1 else 'story'} created: {', '.join(fix_keys)}."
        _jira_transition_safe(coding_failure_key, "In Review", comment)
    return "completed", {"route": "agent", "outcomes": outcomes}


def _raise_pr(service, finding, result) -> str | None:
    """Commit fixed files and open a GitHub PR. Returns the PR URL or None on failure."""
    repo = Path(service["path"]).resolve()
    fixed = result.get("fixed_files") or []
    if not fixed:
        return None
    try:
        branch = f"agentready/fix-{finding['id']}-{finding.get('check_id', 'finding')}"
        subprocess.run(["git", "-C", str(repo), "checkout", "-B", branch], check=True, capture_output=True)
        for f in fixed:
            subprocess.run(["git", "-C", str(repo), "add", f], check=True, capture_output=True)
        msg = f"fix: {finding.get('title', 'gap finding')} [AgentReady]\n\n{result.get('summary', '')[:500]}"
        subprocess.run(["git", "-C", str(repo), "commit", "-m", msg], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "push", "-u", "origin", branch], check=True, capture_output=True)
        pr = subprocess.run(
            ["gh", "pr", "create", "--title", f"fix: {finding.get('title', 'gap finding')}",
             "--body", f"Automated fix by AgentReady fix agent.\n\n{result.get('summary', '')}\n\nJira: {finding.get('jira_key', '')}",
             "--head", branch, "--base", "main"],
            cwd=str(repo), capture_output=True, text=True, check=True,
        )
        return pr.stdout.strip()
    except Exception as e:
        return None


def run_fix(service, run_id, settings, source, record, totals=None, finding_ids=None, fix_instructions=None):
    """Run the fix agent against open findings. Transitions Jira stories through the fix lifecycle."""
    findings = store.list_findings(service_id=service["id"])
    # Deduplicate: keep only the latest finding per check_id (highest id = most recent run)
    seen: dict = {}
    for f in sorted(findings, key=lambda x: x["id"]):
        seen[f["check_id"]] = f
    open_findings = [f for f in seen.values()
                     if f["status"] not in ("verified", "needs_decision", "cant_fix", "wont_fix")]
    if finding_ids is not None:
        open_findings = [f for f in open_findings if f["id"] in finding_ids]
    if not open_findings:
        return "completed", {"note": "No open findings to fix.", "outcomes": []}
    model = settings.get("fix_model") or settings.get("gap_model") or settings.get("coding_model", "")
    outcomes = []
    for finding in open_findings:
        jira_key = finding.get("jira_key")
        # Transition to In Progress — fix agent is picking this up
        _jira_transition_safe(jira_key, "In Progress", "Fix agent is working on this.")
        try:
            human_instr = (fix_instructions or {}).get(finding["id"])
            result = fix_agent.run(service, finding, settings, model, record, totals=totals,
                                   human_decision=finding.get("decision_choice") or None,
                                   human_instruction=human_instr)
        except Exception as e:
            record({"step": 0, "tool": None, "note": f"Fix agent crashed on finding '{finding['title']}': {e}"})
            outcomes.append({"finding_id": finding["id"], "finding_title": finding["title"],
                             "jira_key": jira_key, "error": str(e)})
            continue
        if result:
            # Agent flagged this as something only a human can do (keys, external setup, infra)
            if result["confidence"] == "low" and result.get("cant_fix"):
                store.flag_cant_fix(finding["id"], result["summary"])
                record({"step": 0, "tool": "flag_cant_fix", "note": f"Cannot fix — human action required: {finding['title']}"})
                _jira_transition_safe(jira_key, "In Progress", f"Fix agent cannot resolve this — human action required:\n\n{result['summary']}")
                outcomes.append({
                    "finding_id": finding["id"],
                    "finding_title": finding["title"],
                    "jira_key": jira_key,
                    "cant_fix": True,
                    "instructions": result["summary"],
                })
                continue
            # Low confidence = agent needs a human to pick a direction before it can proceed
            if result["confidence"] == "low":
                store.flag_needs_decision(finding["id"], result["summary"])
                record({"step": 0, "tool": "flag_decision", "note": f"Flagged for human decision: {finding['title']}"})
                _jira_transition_safe(jira_key, "In Progress", f"Fix agent needs human input:\n\n{result['summary']}")
                outcomes.append({
                    "finding_id": finding["id"],
                    "finding_title": finding["title"],
                    "jira_key": jira_key,
                    "needs_decision": True,
                    "suggestion": result["summary"],
                })
                continue
            # Commit changes and raise a PR
            pr_url = _raise_pr(service, finding, result)
            diff_text = "\n\n".join(
                f"File: {d['file']}\n{d['diff'][:800]}" for d in result.get("diffs", [])
            ) or "No diff available."
            comment = (
                f"Fix agent applied changes (confidence: {result['confidence']}).\n\n"
                f"{result['summary']}\n\n"
                f"Diff:\n{diff_text}\n\n"
                + (f"Pull request: {pr_url}\n\n" if pr_url else "")
                + "Awaiting recheck to confirm gap is closed."
            )
            _jira_transition_safe(jira_key, "Ready for QA", comment)
            outcomes.append({
                "finding_id": finding["id"],
                "finding_title": finding["title"],
                "jira_key": jira_key,
                "fixed_files": result["fixed_files"],
                "summary": result["summary"],
                "confidence": result["confidence"],
                "diffs": result["diffs"],
                "pr_url": pr_url,
            })
        else:
            _jira_transition_safe(jira_key, "In Progress", "Fix agent could not produce a result — needs manual fix.")
            outcomes.append({
                "finding_id": finding["id"],
                "finding_title": finding["title"],
                "jira_key": jira_key,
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
    "pipeline": lambda s: f"Full pipeline on {s['name']}",
}


def start_pipeline(service):
    """Start the full assess → gap → fix pipeline in the background.

    Returns the gap run_id. The pipeline runs until all findings are fixed,
    or it pauses when any finding is flagged needs_decision or cant_fix
    (human input required).
    """
    global _thread
    with _lock:
        if busy():
            raise JobError("An agent is already running.")
        settings = live_settings()
        settings = {**_run_settings(settings, "gap", settings["gap_model"]),
                    "_routed": settings}  # fix rounds start again from the routed settings
        run_id = store.create_agent_run(service["id"], "gap", TITLES["gap"](service),
                                        settings["gap_model"])
        _thread = threading.Thread(
            target=_run_pipeline,
            args=(service, run_id, settings),
            daemon=True,
        )
        _thread.start()
        return run_id


INFRA_ERRORS = ("rate limit", "429", "timed out", "read operation timed out",
                "daily request limit", "credits exhausted")


def _register(service, run_id, kind, model, status, totals, cfg_hash, cfg, error=""):
    """Score a finished pipeline run and update its model version's registry row,
    the same way _run does, so Scan & Fix runs also train the router."""
    try:
        if status == "error" and any(s in error.lower() for s in INFRA_ERRORS):
            return  # provider trouble says nothing about the model version
        if kind == "gap" and totals.get("citation_attempts") is not None:
            store.save_hallucination_stats(run_id, totals.get("hallucination_count", 0),
                                           totals.get("citation_attempts", 0))
        if kind == "gap" and status == "completed":
            er = eval_mod.eval_from_findings(service["id"], store.list_findings(service_id=service["id"]))
            if er.ground_truth:
                store.save_eval_scores(run_id, er.precision, er.recall, er.f1,
                                       len(er.found), len(er.hallucinated), len(er.missed), len(er.ground_truth))
        if model:
            store.upsert_model_registry(model, kind, cfg_hash, cfg)
    except Exception:
        pass  # registry/eval scoring is best-effort; never crash a run


def _run_pipeline(service, gap_run_id, settings):
    """Background: script assess → gap → fix (up to 3 rounds), pausing for human input."""
    # 1. Script assessment (synchronous, fast)
    store.assess(service["id"], "pipeline")

    # 2. Gap agent — reuses the already-created run_id
    trace = []
    totals: dict = {"prompt_tokens": 0, "completion_tokens": 0}

    def record(entry):
        trace.append(entry)
        store.save_trace(gap_run_id, trace)

    cfg = model_config.build_config("gap", settings)
    cfg_hash = model_config.config_hash(cfg)
    try:
        status, result = run_gap(service, gap_run_id, settings, None, record, totals)
        store.finish_agent_run(gap_run_id, status, result,
                               prompt_tokens=totals["prompt_tokens"],
                               completion_tokens=totals["completion_tokens"],
                               cost_usd=llm.simulated_cost(settings["gap_model"], totals["prompt_tokens"],
                                                           totals["completion_tokens"]),
                               system_prompt_hash=cfg_hash)
        _register(service, gap_run_id, "gap", settings["gap_model"], status, totals, cfg_hash, cfg)
    except Exception as e:
        store.finish_agent_run(gap_run_id, "error", error=str(e), system_prompt_hash=cfg_hash)
        _register(service, gap_run_id, "gap", settings["gap_model"], "error", totals, cfg_hash, cfg, str(e))
        return

    # 3. Fix rounds — keep fixing until nothing left or human input needed
    MAX_ROUNDS = 3
    for round_num in range(1, MAX_ROUNDS + 1):
        open_findings = [f for f in store.list_findings(service_id=service["id"])
                         if f["status"] not in ("verified", "needs_decision", "cant_fix", "wont_fix")]
        if not open_findings:
            break

        fix_model = settings.get("fix_model") or settings["gap_model"]
        fix_settings = _run_settings(settings.get("_routed", settings), "fix", fix_model)
        fix_run_id = store.create_agent_run(service["id"], "fix", TITLES["fix"](service), fix_model)
        fix_trace: list = []
        fix_totals: dict = {"prompt_tokens": 0, "completion_tokens": 0}

        def fix_record(entry, _fix_trace=fix_trace, _fix_run_id=fix_run_id):
            _fix_trace.append(entry)
            store.save_trace(_fix_run_id, _fix_trace)

        fix_cfg = model_config.build_config("fix", fix_settings)
        fix_cfg_hash = model_config.config_hash(fix_cfg)
        try:
            fix_status, fix_result = run_fix(service, fix_run_id, fix_settings, None, fix_record, fix_totals)
            store.finish_agent_run(fix_run_id, fix_status, fix_result,
                                   prompt_tokens=fix_totals["prompt_tokens"],
                                   completion_tokens=fix_totals["completion_tokens"],
                                   cost_usd=llm.simulated_cost(fix_model, fix_totals["prompt_tokens"],
                                                               fix_totals["completion_tokens"]),
                                   system_prompt_hash=fix_cfg_hash)
            _register(service, fix_run_id, "fix", fix_model, fix_status, fix_totals, fix_cfg_hash, fix_cfg)
        except Exception as e:
            store.finish_agent_run(fix_run_id, "error", error=str(e), system_prompt_hash=fix_cfg_hash)
            _register(service, fix_run_id, "fix", fix_model, "error", fix_totals, fix_cfg_hash, fix_cfg, str(e))
            break

        # Pause if any findings now need human input — let the human act then reassess
        pending = [f for f in store.list_findings(service_id=service["id"])
                   if f["status"] in ("needs_decision", "cant_fix")]
        if pending:
            break
