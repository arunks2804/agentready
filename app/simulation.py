"""Prepared agent results for the demo. Nothing here calls a model.

Every run from this module is stored with the model name "Simulated", and the screens
label it. Script checks, prepared fixes and reassessment stay real.
"""
import json
import shutil
import time

from . import jira_client, store

MODEL = "Simulated"
STEP_SECONDS = 0.5


def _data(service):
    return json.loads((store.SAMPLES / "simulation" / f"{service['id']}.json").read_text(encoding="utf-8"))


def available(service):
    return (store.SAMPLES / "simulation" / f"{service['id']}.json").is_file()


def _play(trace, record):
    for number, entry in enumerate(trace, 1):
        time.sleep(STEP_SECONDS)
        record({"step": number, **entry})


def _applied(service):
    return {cite for fix in service["fixes"] if fix["applied"] for cite in fix["cites"]}


def blocked_reason(service, kind):
    """The agreed order: gap → fix → recheck → coding."""
    pending = [f for f in service["findings"] if f["source"] != "script" and f["status"] != "verified"]
    if kind == "diagnose":
        return "Diagnosis is available only with real agents."
    if kind == "fix" and not pending:
        return "No open agent findings to fix. Run a gap analysis first."
    if kind == "coding" and pending:
        return "Fix the findings and reassess before the Coding Agent runs."
    return None


def _jira_create_story(service, finding, epic_key):
    try:
        evidence_lines = "\n".join(
            f"  • {e.get('ref', '?')}: \"{e.get('detail', '')}\"" for e in finding.get("evidence", [])
        )
        result = jira_client.create_story(
            summary=f"[AgentReady] {finding['title']}",
            description=(
                f"{finding.get('explanation', '')}\n\n"
                f"Recommendation: {finding.get('recommendation', '')}\n\n"
                f"Evidence:\n{evidence_lines}"
            ),
            epic_key=epic_key,
            service_id=service["id"],
            labels_extra=[f"severity:{finding.get('severity', 'medium')}", "gap-finding",
                          f"dimension:{finding.get('dimension', '')}"],
        )
        return result.get("key")
    except jira_client.JiraError:
        return None


def run_gap(service, run_id, _settings, _source, record, totals=None):
    data = _data(service)["gap"]
    _play(data["trace"], record)
    proposals = [{**p, "provenance": "simulated"} for p in data["findings"]]
    outcomes = [store.record_agent_finding(service, p, run_id) for p in proposals]

    # Create Jira Epic + one Story per new finding (best-effort)
    new_findings = [o for o in outcomes if o.get("action") == "created"]
    if new_findings:
        try:
            import datetime
            epic = jira_client.create_epic(
                summary=f"AgentReady: {service['name']} assessment — {datetime.date.today().isoformat()}",
                description=f"Gap analysis run #{run_id} on {service['name']}.",
                service_id=service["id"],
            )
            epic_key = epic.get("key")
        except jira_client.JiraError:
            epic_key = None
        for outcome in new_findings:
            finding = store.get_finding(outcome["id"])
            if finding:
                story_key = _jira_create_story(service, finding, epic_key)
                if story_key:
                    store.set_finding_jira_keys(finding["id"], jira_key=story_key, jira_epic_key=epic_key)
                    outcome["jira_key"] = story_key

    return "completed", {"simulated": True, "outcomes": outcomes}


def run_recheck(service, _run_id, _settings, _source, record, totals=None):
    applied = _applied(service)
    outcomes = []
    rows = [f for f in store.list_findings(service_id=service["id"]) if f["source"] != "script" and f["status"] != "verified"]
    for number, finding in enumerate(rows, 1):
        done = any(e.get("ref") in applied for e in finding["evidence"])
        reason = "Simulated check: the prepared fix is in the repository." if done else "Simulated check: no fix applied."
        store.resolve_agent_finding(finding["id"], done, reason)
        record({"step": number, "tool": "recheck", "result": f"{finding['title']}: {reason}"})
        outcomes.append({"id": finding["id"], "title": finding["title"], "action": "resolved" if done else "still_present", "by": "simulation"})
    return "completed", {"simulated": True, "outcomes": outcomes}


def run_fix(service, _run_id, _settings, _source, record, totals=None):
    findings = [f for f in store.list_findings(service_id=service["id"])
                if f["source"] != "script" and f["status"] != "verified"]
    if not findings:
        return "completed", {"note": "No open agent findings to fix.", "outcomes": []}

    fixes = store.list_fixes(service)
    unapplied = [f for f in fixes if not f["applied"]]
    if not unapplied:
        return "completed", {"note": "No unapplied prepared fix.", "outcomes": []}

    fix = unapplied[0]
    fix_files_dir = store.SAMPLES / "fixes" / service["id"] / fix["id"] / "files"

    for step, entry in enumerate([
        {"tool": "read_file",  "args": {"path": "README.md"},
         "result": "Simulated: read README.md — found Stripe and PostgreSQL references."},
        {"tool": "read_file",  "args": {"path": "src/main.py"},
         "result": "Simulated: read src/main.py — no SQLAlchemy, no Stripe; plain dict storage."},
        {"tool": "write_file", "args": {"path": "README.md"},
         "result": "Simulated: rewrote README Stack section to reflect in-memory storage."},
        {"tool": "submit_fix", "result": "Fix submitted with confidence: high."},
    ], 1):
        time.sleep(STEP_SECONDS)
        record({"step": step, **entry})

    # Apply the prepared fix files to the workspace
    shutil.copytree(fix_files_dir, service["path"], dirs_exist_ok=True)

    # Transition Jira tickets and mark findings as awaiting verification
    outcomes = []
    for finding in findings:
        cited = {e.get("ref") for e in finding["evidence"]}
        if cited & set(fix.get("cites", [])):
            with store.connect() as conn:
                conn.execute(
                    "UPDATE findings SET status='awaiting_verification' WHERE id=?",
                    (finding["id"],),
                )
            jira_key = finding.get("jira_key")
            if jira_key:
                try:
                    jira_client.add_comment(jira_key, "Fix agent applied correction to README.md.")
                    jira_client.transition(jira_key, "In Progress")
                except jira_client.JiraError:
                    pass
        outcomes.append({
            "finding_id": finding["id"],
            "finding_title": finding["title"],
            "fixed_files": ["README.md"],
            "summary": "Rewrote README Stack section: removed Stripe and PostgreSQL references; documented in-memory storage.",
            "confidence": "high",
        })

    return "completed", {"simulated": True, "outcomes": outcomes}


def run_coding(service, _run_id, _settings, _source, record, totals=None):
    data = _data(service)["coding"]
    _play(data["trace"], record)
    return "passed", {"simulated": True, **data["result"]}


RUNNERS = {"gap": run_gap, "fix": run_fix, "recheck": run_recheck, "coding": run_coding}
