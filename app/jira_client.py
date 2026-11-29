"""Jira Cloud REST API v3 client.

Reads stories, creates sub-tasks for gap findings, updates statuses,
and posts comments. Uses Basic Auth (email + API token) — no extra deps.
"""
import base64
import json
import os
import subprocess
import urllib.error
import urllib.request


class JiraError(RuntimeError):
    pass


def _keychain_token(account: str, service: str = "jira-agentready") -> str | None:
    """Read the Jira API token from macOS Keychain. Returns None if not found."""
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-a", account, "-s", service, "-w"],
            capture_output=True, text=True, timeout=5,
        )
        token = result.stdout.strip()
        return token if token else None
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None


def _creds() -> dict:
    url = os.environ.get("JIRA_URL", "https://arunksrinivas.atlassian.net").rstrip("/")
    project = os.environ.get("JIRA_PROJECT_KEY", "AG")
    email = os.environ.get("JIRA_EMAIL", "arun_ksrinivas@yahoo.co.in")

    # Try macOS Keychain first, fall back to env var / .env
    token = _keychain_token(email) or os.environ.get("JIRA_API_TOKEN", "")
    if not token:
        raise JiraError(
            "No Jira API token found. Add it to macOS Keychain:\n"
            f'  security add-generic-password -a "{email}" -s "jira-agentready" -w "YOUR_TOKEN"\n'
            "Or set JIRA_API_TOKEN in the .env file."
        )
    auth = base64.b64encode(f"{email}:{token}".encode()).decode()
    return {"url": url, "project": project, "auth": f"Basic {auth}"}


def _req(method: str, path: str, body: dict | None = None) -> dict:
    creds = _creds()
    url = f"{creds['url']}/rest/api/3{path}"
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={
            "Authorization": creds["auth"],
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            text = r.read()
            return json.loads(text) if text else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:400]
        raise JiraError(f"Jira {method} {path} → {e.code}: {detail}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise JiraError(f"Cannot reach Jira: {e}") from e


# ── Queries ───────────────────────────────────────────────────────────────────

def get_stories(status: str | None = None, service_id: str | None = None) -> list[dict]:
    """Return issues from the project, optionally filtered by status and/or service label."""
    creds = _creds()
    jql_parts = [f'project = "{creds["project"]}"', 'issueType != Sub-task']
    if status:
        jql_parts.append(f'status = "{status}"')
    if service_id:
        jql_parts.append(f'labels = "service:{service_id}"')
    jql = " AND ".join(jql_parts) + " ORDER BY updated DESC"
    result = _req("POST", "/search/jql", {
        "jql": jql, "maxResults": 50,
        "fields": ["summary", "status", "description", "labels", "assignee", "priority", "issuetype"],
    })
    return [_flatten(i) for i in result.get("issues", [])]


def get_story(issue_key: str) -> dict:
    result = _req("GET", f"/issue/{issue_key}?fields=summary,status,description,labels,assignee,priority,issuetype,subtasks")
    return _flatten(result)


def get_subtasks(parent_key: str) -> list[dict]:
    story = get_story(parent_key)
    return [get_story(s["key"]) for s in story.get("subtasks", [])]


def _flatten(issue: dict) -> dict:
    f = issue.get("fields", {})
    return {
        "key": issue.get("key"),
        "summary": f.get("summary", ""),
        "status": (f.get("status") or {}).get("name", ""),
        "description": _extract_text(f.get("description")),
        "labels": f.get("labels", []),
        "assignee": ((f.get("assignee") or {}).get("displayName")),
        "priority": ((f.get("priority") or {}).get("name")),
        "type": ((f.get("issuetype") or {}).get("name")),
        "subtasks": f.get("subtasks", []),
    }


def _extract_text(doc: dict | None) -> str:
    """Extract plain text from Atlassian Document Format."""
    if not doc:
        return ""
    parts = []
    for block in (doc.get("content") or []):
        for inline in (block.get("content") or []):
            if inline.get("type") == "text":
                parts.append(inline.get("text", ""))
    return " ".join(parts)


# ── Writes ────────────────────────────────────────────────────────────────────

def create_subtask(parent_key: str, summary: str, description: str,
                   service_id: str | None = None) -> dict:
    """Create a sub-task under parent_key for a gap finding."""
    creds = _creds()
    labels = [f"agentready", f"gap-finding"]
    if service_id:
        labels.append(f"service:{service_id}")
    body = {
        "fields": {
            "project": {"key": creds["project"]},
            "parent": {"key": parent_key},
            "issuetype": {"name": "Subtask"},
            "summary": summary,
            "description": _to_adf(description),
            "labels": labels,
        }
    }
    result = _req("POST", "/issue", body)
    return {"key": result.get("key"), "url": f"{creds['url']}/browse/{result.get('key')}"}


def create_epic(summary: str, description: str, service_id: str | None = None) -> dict:
    """Create an Epic in the project."""
    creds = _creds()
    labels = ["agentready"]
    if service_id:
        labels.append(f"service:{service_id}")
    body = {
        "fields": {
            "project": {"key": creds["project"]},
            "issuetype": {"name": "Epic"},
            "summary": summary,
            "description": _to_adf(description),
            "labels": labels,
        }
    }
    result = _req("POST", "/issue", body)
    return {"key": result.get("key"), "url": f"{creds['url']}/browse/{result.get('key')}"}


def create_story(summary: str, description: str, epic_key: str | None = None,
                 service_id: str | None = None, labels_extra: list[str] | None = None) -> dict:
    """Create a Story, optionally linked to an Epic."""
    creds = _creds()
    labels = ["agentready"]
    if service_id:
        labels.append(f"service:{service_id}")
    if labels_extra:
        labels.extend(labels_extra)
    fields: dict = {
        "project": {"key": creds["project"]},
        "issuetype": {"name": "Story"},
        "summary": summary,
        "description": _to_adf(description),
        "labels": labels,
    }
    # Link to parent epic using the standard parent field (next-gen / team-managed)
    if epic_key:
        fields["parent"] = {"key": epic_key}
    result = _req("POST", "/issue", {"fields": fields})
    return {"key": result.get("key"), "url": f"{creds['url']}/browse/{result.get('key')}"}


def create_gap_story(service_id: str, summary: str, description: str) -> dict:
    """Create a top-level story for gap findings when no parent story exists."""
    creds = _creds()
    body = {
        "fields": {
            "project": {"key": creds["project"]},
            "issuetype": {"name": "Story"},
            "summary": summary,
            "description": _to_adf(description),
            "labels": ["agentready", "gap-finding", f"service:{service_id}"],
        }
    }
    result = _req("POST", "/issue", body)
    return {"key": result.get("key"), "url": f"{creds['url']}/browse/{result.get('key')}"}


def delete_issue(issue_key: str) -> None:
    """Permanently delete an issue."""
    _req("DELETE", f"/issue/{issue_key}")


def add_comment(issue_key: str, text: str) -> None:
    body = {"body": _to_adf(text)}
    _req("POST", f"/issue/{issue_key}/comment", body)


def transition(issue_key: str, status_name: str) -> None:
    """Move a ticket to a named status (e.g. 'In Progress', 'Done', 'Ready for QA')."""
    transitions = _req("GET", f"/issue/{issue_key}/transitions").get("transitions", [])
    match = next((t for t in transitions if t["name"].lower() == status_name.lower()), None)
    if not match:
        available = [t["name"] for t in transitions]
        raise JiraError(f"No transition '{status_name}' on {issue_key}. Available: {available}")
    _req("POST", f"/issue/{issue_key}/transitions", {"transition": {"id": match["id"]}})


def link_service(issue_key: str, service_id: str) -> None:
    """Add a service label to an existing ticket so AgentReady can find it."""
    story = get_story(issue_key)
    labels = list(set(story.get("labels", []) + [f"service:{service_id}", "agentready"]))
    _req("PUT", f"/issue/{issue_key}", {"fields": {"labels": labels}})


# ── Status check ──────────────────────────────────────────────────────────────

def status() -> dict:
    """Return connection status — called by /api/jira endpoint."""
    try:
        creds = _creds()
        result = _req("GET", f"/project/{creds['project']}")
        return {
            "connected": True,
            "project_name": result.get("name", creds["project"]),
            "project_key": creds["project"],
            "url": creds["url"],
            "error": None,
        }
    except JiraError as e:
        return {"connected": False, "error": str(e), "project_name": None, "project_key": None}


# ── ADF helpers ───────────────────────────────────────────────────────────────

def _to_adf(text: str) -> dict:
    """Convert plain text to minimal Atlassian Document Format."""
    paragraphs = []
    for line in text.strip().split("\n\n"):
        paragraphs.append({
            "type": "paragraph",
            "content": [{"type": "text", "text": line.strip()}],
        })
    return {"version": 1, "type": "doc", "content": paragraphs or [
        {"type": "paragraph", "content": [{"type": "text", "text": text}]}
    ]}
