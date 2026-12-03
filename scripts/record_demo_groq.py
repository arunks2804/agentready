"""Record the AgentReady gap → Jira → fix → Jira → recheck demo with live Groq calls.

Scenario: NovaPay payments-service, real Groq LLM calls (llama-3.3-70b).
Gap agent finds gaps → Jira Epic + Stories created (To Do) →
Fix agent patches files → Jira moves to Dev Complete →
Recheck validates fix → Jira moves to Accepted.

Jira scenes use the Python API (Keychain auth) to fetch live ticket data and
display it as a styled slide — no browser sign-in required.

Usage:
    python scripts/record_demo_groq.py              # -> docs/demo/agentready-groq-demo.mp4
    python scripts/record_demo_groq.py --headed     # watch the browser
    python scripts/record_demo_groq.py --no-video   # dry-run, no audio or video
"""
from __future__ import annotations

import argparse
import html as htmllib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.record_demo import (  # noqa: E402
    AUDIO, Demo, Narrator, Scene, expect, mux,
)

OUT = ROOT / "docs" / "demo"
PORT = 8020
BASE = f"http://127.0.0.1:{PORT}"
SERVICE_ID = "payments-service"
JIRA_BASE = "https://arunksrinivas.atlassian.net"
JIRA_PROJECT = "AG"
AGENT_TIMEOUT_MS = 600_000  # 10 minutes


# ── Local API helpers ─────────────────────────────────────────────────────────

def _api(path: str, method: str = "GET", body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"{BASE}/api{path}", data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body_text = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} {e.reason} on {method} {path}: {body_text}") from e


def _latest_run(service_id: str, kind: str) -> dict | None:
    detail = _api(f"/services/{service_id}")
    runs = detail.get("agent_runs", [])
    return next((r for r in runs if r["kind"] == kind), None)


def _wait_for_run(run_id: int, label: str) -> dict:
    for _ in range(AGENT_TIMEOUT_MS // 2000):
        run = _api(f"/agent-runs/{run_id}")
        if run["status"] in ("error", "failed"):
            detail = run.get("error") or (run.get("result") or {}).get("note") or "unknown error"
            raise RuntimeError(f"{label} {run['status']}: {detail}")
        if run["status"] not in ("running", "queued"):
            return run
        time.sleep(2)
    raise RuntimeError(f"{label} did not finish within timeout")


def _wait_until_idle(timeout_s: int = 30) -> None:
    """Wait until the backend reports no running agent thread."""
    for _ in range(timeout_s // 2):
        status = _api("/llm")
        if not status.get("running", False):
            return
        time.sleep(2)
    # Proceed anyway — the agent may have finished and the flag is stale.


def _jira_keys_from_run(run: dict) -> tuple[str | None, list[str]]:
    outcomes = (run.get("result") or {}).get("outcomes", [])
    epic, stories = None, []
    for o in outcomes:
        if o.get("jira_epic_key") and not epic:
            epic = o["jira_epic_key"]
        if o.get("jira_key"):
            stories.append(o["jira_key"])
    return epic, stories


# ── Jira API (Python, Keychain auth) ─────────────────────────────────────────

def _jira_story(key: str) -> dict | None:
    try:
        sys.path.insert(0, str(ROOT))
        from app import jira_client
        return jira_client.get_story(key)
    except Exception:
        return None


def _jira_comments(key: str) -> list[str]:
    try:
        from app import jira_client
        creds = jira_client._creds()
        result = jira_client._req("GET", f"/issue/{key}/comment?maxResults=5")
        texts = []
        for c in result.get("comments", []):
            body = c.get("body") or {}
            text = ""
            for block in (body.get("content") or []):
                for inline in (block.get("content") or []):
                    if inline.get("type") == "text":
                        text += inline.get("text", "")
            if text.strip():
                texts.append(text.strip()[:600])
        return texts
    except Exception:
        return []


# ── Jira slide builders ───────────────────────────────────────────────────────

_STATUS_COLORS = {
    "To Do": ("#DFE1E6", "#42526E"),
    "In Progress": ("#DEEBFF", "#0052CC"),
    "Dev Complete": ("#E3FCEF", "#006644"),
    "QA in Progress": ("#EAE6FF", "#403294"),
    "Accepted": ("#E3FCEF", "#006644"),
    "Done": ("#E3FCEF", "#006644"),
}


def _status_badge(status: str) -> str:
    bg, fg = _STATUS_COLORS.get(status, ("#DFE1E6", "#42526E"))
    return (f'<span style="background:{bg};color:{fg};padding:3px 10px;border-radius:3px;'
            f'font-size:13px;font-weight:700;text-transform:uppercase;letter-spacing:.06em">'
            f'{htmllib.escape(status)}</span>')


def _jira_ticket_slide(key: str, story: dict, comment_preview: str = "") -> str:
    status = story.get("status", "To Do")
    summary = htmllib.escape(story.get("summary", key))
    desc = htmllib.escape((story.get("description") or "")[:300])
    badge = _status_badge(status)
    comment_html = ""
    if comment_preview:
        snippet = htmllib.escape(comment_preview[:400])
        comment_html = f"""
        <div style="margin-top:20px;border-top:1px solid #DFE1E6;padding-top:14px">
          <div style="font-size:12px;color:#5E6C84;font-weight:600;margin-bottom:6px">LATEST COMMENT</div>
          <pre style="font-size:11px;line-height:1.5;color:#172B4D;white-space:pre-wrap;
               background:#F4F5F7;padding:10px;border-radius:4px;margin:0">{snippet}</pre>
        </div>"""
    return f"""
    <div style="background:#fff;border-radius:8px;padding:28px 32px;max-width:860px;
         box-shadow:0 4px 24px rgba(0,0,0,.18);font-family:-apple-system,'Segoe UI',sans-serif;
         border-left:4px solid #0052CC">
      <div style="display:flex;align-items:center;gap:14px;margin-bottom:16px">
        <span style="font-size:12px;color:#5E6C84;font-weight:700">🔗 {htmllib.escape(JIRA_BASE)}/browse/{htmllib.escape(key)}</span>
        {badge}
      </div>
      <div style="font-size:11px;color:#5E6C84;margin-bottom:6px;font-weight:700">
        {htmllib.escape(JIRA_PROJECT)} · {htmllib.escape(key)} · Story
      </div>
      <div style="font-size:22px;font-weight:700;color:#172B4D;margin-bottom:14px;line-height:1.3">
        {summary}
      </div>
      <div style="font-size:13px;color:#42526E;line-height:1.6">{desc}</div>
      {comment_html}
    </div>"""


def _jira_epic_slide(epic_key: str, story_keys: list[str]) -> str:
    story_rows = "".join(
        f'<div style="padding:8px 0;border-bottom:1px solid #F4F5F7;font-size:13px;color:#0052CC;font-weight:600">'
        f'🔖 {htmllib.escape(k)} &nbsp;<span style="color:#42526E;font-weight:400">— gap finding, To Do</span></div>'
        for k in story_keys
    )
    return f"""
    <div style="background:#fff;border-radius:8px;padding:28px 32px;max-width:860px;
         box-shadow:0 4px 24px rgba(0,0,0,.18);font-family:-apple-system,'Segoe UI',sans-serif;
         border-left:4px solid #6554C0">
      <div style="font-size:12px;color:#5E6C84;font-weight:700;margin-bottom:6px">
        {htmllib.escape(JIRA_PROJECT)} · {htmllib.escape(epic_key)} · Epic
      </div>
      <div style="font-size:22px;font-weight:700;color:#172B4D;margin-bottom:16px">
        🏔 AgentReady: payments-service assessment
      </div>
      <div style="font-size:12px;color:#5E6C84;font-weight:700;margin-bottom:6px">STORIES</div>
      {story_rows}
      <div style="margin-top:14px;font-size:12px;color:#5E6C84">
        Created automatically by AgentReady gap agent run
      </div>
    </div>"""


def _jira_scene_slide(d: Demo, inner_html: str, kicker: str) -> None:
    """Show a slide that looks like a Jira overlay — dark background, centered card."""
    full = f"""
    <div style="display:flex;flex-direction:column;align-items:center;width:100%">
      <div style="font-size:11px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;
           color:#8dbdf3;margin-bottom:20px">{htmllib.escape(kicker)}</div>
      {inner_html}
    </div>"""
    d.slide(full)


# ── Main demo ─────────────────────────────────────────────────────────────────

def run(args) -> Path | None:
    narrator = Narrator(args.voice, enabled=not (args.no_video or args.silent), speed=args.speed)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        ctx_opts: dict = {"viewport": {"width": 1920, "height": 1080}, "color_scheme": "light"}
        if not args.no_video:
            ctx_opts |= {
                "record_video_dir": str(AUDIO / "video"),
                "record_video_size": {"width": 1920, "height": 1080},
            }
        ctx = browser.new_context(**ctx_opts)
        page = ctx.new_page()
        narrator.t0 = time.monotonic()
        # Switch the fresh server to the right provider before anything else.
        if args.ollama:
            # Local Ollama — llama3.1:8b for exact quoting, no thinking overhead
            _api("/settings", "PUT", {
                "mode": "real", "provider": "ollama",
                "api_key": "", "aws_region": "us-east-1",
                "base_url": "http://localhost:11434",
                "allowed_models": ["llama3.1:8b"], "timeout_s": 300, "run_budget_s": 1800,
                "num_ctx": 16384, "num_predict": 2048,
                "gap_max_steps": 12, "coding_max_steps": 14,
                "test_timeout_s": 30,
            })
        else:
            # Groq — API key read from macOS Keychain by the app
            _api("/settings", "PUT", {
                "mode": "real", "provider": "groq",
                "api_key": "",
                "aws_region": "us-east-1", "base_url": "http://localhost:11434",
                # openai/gpt-oss-120b: larger model for better instruction following
                "allowed_models": ["openai/gpt-oss-120b"], "timeout_s": 300, "run_budget_s": 1200,
                "num_ctx": 12288, "num_predict": 2048,
                "gap_max_steps": 15, "coding_max_steps": 15,
                "test_timeout_s": 30,
            })

        page.set_default_timeout(60_000)
        page.goto(BASE, wait_until="networkidle")
        page.wait_for_timeout(1000)
        # Seed may leave "notifications-service" as current (not in demo DB), so
        # select the target service before waiting for h1 to appear in the view.
        page.wait_for_selector("#service-select")
        page.select_option("#service-select", value=SERVICE_ID)
        page.wait_for_selector("h1")
        d = Demo(page, narrator)
        d.install()

        # ── Opening slide ────────────────────────────────────────────────────
        provider_note = "Local Ollama · Llama 3.1 8B · Real Jira lifecycle · NovaPay payments-service" if args.ollama else "Live Groq · GPT-OSS 120B · Real Jira lifecycle · NovaPay payments-service"
        d.slide(
            '<div class="kicker">NovaPay · payments-service</div>'
            '<h1>AgentReady</h1>'
            '<p class="lead">Find gaps before AI coding agents are assigned work. '
            'Fix them. Prove the fix. Close the ticket.</p>'
            f'<div class="note">{provider_note}</div>'
        )
        with Scene(d, "This is AgentReady. It finds gaps in a service before AI coding agents "
                      "are assigned work on it, fixes those gaps, and proves the fix through "
                      "reassessment. Every model call is real: live Groq, the NovaPay payments "
                      "service, and a real Jira project.", pad=0.5):
            pass
        d.slide(None)

        # ── Select service ───────────────────────────────────────────────────
        with Scene(d, "We start on the NovaPay payments service. This is a fictional payment "
                      "gateway — the kind of service that sits in front of Stripe or Adyen and "
                      "handles merchant-facing APIs.", pad=0.3):
            d.point(page.locator("#service-select"), settle=400)
            page.select_option("#service-select", value=SERVICE_ID)
            page.wait_for_timeout(600)

        # ── Assess readiness ─────────────────────────────────────────────────
        with Scene(d, "We assess readiness. The script checks run first — seventeen checks "
                      "across eight dimensions. Then the Gap Analysis Agent reviews what "
                      "scripts cannot judge.", pad=0.4):
            d.click("#assess", settle=400)
            page.wait_for_selector(".stat", timeout=60_000)

        # payments-service has no coding task, so the assess button won't auto-start
        # the gap agent — start it explicitly via API and show the running banner.
        gap_result = _api(f"/services/{SERVICE_ID}/agent-runs", "POST", {"kind": "gap", "source_run_id": None})
        gap_run_id = gap_result["id"]
        page.wait_for_timeout(1500)
        page.evaluate("typeof route === 'function' && route()")  # soft re-render to show banner

        # Wait for the gap agent to complete (real Groq call)
        with Scene(d, "The Gap Analysis Agent is running now on Groq with GPT-OSS 120B. It reads the "
                      "payments service source files, the OpenAPI contract, and the README, looking "
                      "for documentation that is wrong or missing.", pad=1.0):
            gap_run = _wait_for_run(gap_run_id, "Gap agent")
            gap_outcomes = (gap_run.get("result") or {}).get("outcomes", [])
            if not gap_outcomes:
                raise RuntimeError("Gap agent completed but found no findings — cannot proceed to fix.")

        # ── Show findings ────────────────────────────────────────────────────
        d.go("#/findings", "Findings")
        page.wait_for_timeout(1000)

        with Scene(d, "The agent found gaps. Each finding has a title, a dimension, severity, "
                      "evidence from the files it read, and a recommendation for the fix.", pad=0.5):
            d.show(page.locator(".finding").first)

        # Extract Jira keys from the completed gap run
        epic_key, story_keys = _jira_keys_from_run(gap_run)

        # ── Jira slide: Epic ──────────────────────────────────────────────────
        if epic_key and story_keys:
            with Scene(d, "AgentReady created a Jira Epic for this assessment run, with one "
                          "story per finding. The tickets are live in the AG project right now — "
                          "status To Do, waiting for the fix agent.", pad=0.6):
                _jira_scene_slide(
                    d,
                    _jira_epic_slide(epic_key, story_keys),
                    f"Jira · {JIRA_PROJECT} · Epic created by gap agent",
                )
            page.wait_for_timeout(2000)

        # ── Jira slide: Story (To Do) ─────────────────────────────────────────
        if story_keys:
            first_story_key = story_keys[0]
            story = _jira_story(first_story_key)
            if story:
                with Scene(d, f"Here is the first story — {first_story_key} — status To Do. "
                               "The description contains the agent's evidence: the exact file "
                               "and the offending line.", pad=0.6):
                    _jira_scene_slide(
                        d,
                        _jira_ticket_slide(first_story_key, story),
                        f"Jira · {first_story_key} · To Do",
                    )
                page.wait_for_timeout(2000)
            d.slide(None)
        else:
            first_story_key = None

        # ── Back to AgentReady for fix ────────────────────────────────────────
        with Scene(d, "Back in AgentReady. We run the Fix Agent, which reads the evidence "
                      "files and writes a targeted, minimal change.", pad=0.3):
            d.go("#/findings", "Findings")
            page.wait_for_timeout(800)

        # Ensure the gap agent thread has fully exited before starting fix.
        _wait_until_idle()

        # Start fix agent via API (payments-service uses real mode; button would work too
        # but starting via API avoids a race with the button's own API call).
        fix_result = _api(f"/services/{SERVICE_ID}/agent-runs", "POST", {"kind": "fix", "source_run_id": None})
        fix_run_id = fix_result["id"]
        page.wait_for_timeout(1500)
        page.evaluate("typeof route === 'function' && route()")

        with Scene(d, "The fix agent is working. It has access to the files in the payments "
                      "service repository. It reads before it writes, and changes only what "
                      "the finding says is wrong.", pad=1.0):
            fix_run = _wait_for_run(fix_run_id, "Fix agent")

        with Scene(d, "The fix is applied. The diff shows exactly what changed — the OpenAPI "
                      "contract now documents the missing response code.", pad=0.5):
            diff_el = page.locator(".diff").first
            if diff_el.is_visible():
                d.show(diff_el)
            else:
                page.wait_for_timeout(1500)

        # ── Jira slide: Story (Dev Complete) ─────────────────────────────────
        if first_story_key:
            story = _jira_story(first_story_key)
            comments = _jira_comments(first_story_key)
            comment_preview = comments[-1] if comments else ""
            if story:
                with Scene(d, "AgentReady moved the Jira story to Dev Complete and posted "
                              "the diff as a comment. The team can review the change before "
                              "the recheck runs.", pad=0.6):
                    _jira_scene_slide(
                        d,
                        _jira_ticket_slide(first_story_key, story, comment_preview),
                        f"Jira · {first_story_key} · Dev Complete",
                    )
                page.wait_for_timeout(2000)
            d.slide(None)

        # ── Back to AgentReady for recheck ────────────────────────────────────
        with Scene(d, "Back to AgentReady. The recheck runs the same gap analysis but only "
                      "on findings that have been fixed. A finding closes only when "
                      "reassessment confirms the gap is gone.", pad=0.3):
            d.go("#/", "Payments Service")
            page.wait_for_timeout(600)

        # Ensure the fix agent thread has fully exited before starting recheck.
        _wait_until_idle()

        # Start recheck via API (same pattern as gap/fix — avoids UI conditional logic)
        recheck_result = _api(f"/services/{SERVICE_ID}/agent-runs", "POST", {"kind": "recheck", "source_run_id": None})
        recheck_run_id = recheck_result["id"]
        page.wait_for_timeout(1500)
        page.evaluate("typeof route === 'function' && route()")

        with Scene(d, "The recheck agent is reading the same files the fix agent changed. "
                      "If the gap is gone it closes the finding. If not, it reopens it and "
                      "tells the team.", pad=1.0):
            _wait_for_run(recheck_run_id, "Recheck agent")

        # ── Show closed findings ──────────────────────────────────────────────
        d.go("#/findings", "Findings")
        page.wait_for_timeout(800)
        with Scene(d, "The finding is closed. Reassessment confirmed the fix. The team did "
                      "not close it themselves — AgentReady did, by checking the files.", pad=0.5):
            closed_section = page.locator("section", has_text="Closed").first
            if closed_section.is_visible():
                d.show(closed_section)

        # ── Jira slide: Story (Accepted) ──────────────────────────────────────
        if first_story_key:
            story = _jira_story(first_story_key)
            if story:
                with Scene(d, "In Jira, the story is now Accepted. The lifecycle ran without "
                              "anyone moving the ticket manually — gap found, story opened, "
                              "fix applied, recheck passed, story closed.", pad=0.7):
                    _jira_scene_slide(
                        d,
                        _jira_ticket_slide(first_story_key, story),
                        f"Jira · {first_story_key} · Accepted",
                    )
                page.wait_for_timeout(2500)
            d.slide(None)

        # ── Closing slide ─────────────────────────────────────────────────────
        d.slide(
            '<div class="kicker">AgentReady</div>'
            '<h2>Gap found. Jira raised. Fix applied. Recheck passed. Ticket closed.</h2>'
            '<ul>'
            '<li>Gap agent runs on <b>Groq · GPT-OSS 120B</b> — real model, real files</li>'
            '<li>Jira lifecycle is <b>fully automated</b> — no manual transitions</li>'
            '<li>Fix is <b>minimal and targeted</b> — only what the finding said</li>'
            '<li>Closed by <b>reassessment</b>, not by the team marking it done</li>'
            '</ul>'
            f'<div class="note">Early prototype · NovaPay payments-service · '
            f'Jira project {JIRA_PROJECT}</div>'
        )
        with Scene(d, "AgentReady found the gap, raised the Jira story, applied the fix, "
                      "ran the recheck, and closed the ticket — without anyone moving a "
                      "ticket manually or marking a task done. "
                      "The gap closes only when reassessment confirms it. "
                      "This is AgentReady.", pad=1.2):
            pass

        # ── Finish ────────────────────────────────────────────────────────────
        (AUDIO / "timings.txt").write_text(
            "\n".join(f"{offset:.2f} {path}" for offset, path in narrator.segments) + "\n"
        )
        raw = page.video.path() if not args.no_video else None
        ctx.close()
        browser.close()

    if args.no_video:
        return None
    return mux(Path(raw), narrator.segments, OUT / "agentready-groq-demo.mp4")


def start_server() -> subprocess.Popen:
    env = {**os.environ, "AGENTREADY_VAR": tempfile.mkdtemp(prefix="agentready-groq-demo-")}
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=env,
    )
    for _ in range(100):
        try:
            urllib.request.urlopen(f"{BASE}/api/dimensions", timeout=1)
            return server
        except OSError:
            time.sleep(0.2)
    server.terminate()
    raise RuntimeError("App did not start")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--no-video", action="store_true", help="dry-run only, no audio or video")
    ap.add_argument("--silent", action="store_true", help="record video without narration")
    ap.add_argument("--voice", default="en_GB-cori-high")
    ap.add_argument("--speed", type=float, default=0.95, help="Piper length_scale (>1 is slower)")
    ap.add_argument("--ollama", action="store_true", help="use local Ollama instead of Groq")
    a = ap.parse_args()

    started = time.time()
    app_server = start_server()
    try:
        result = run(a)
    finally:
        app_server.terminate()
    elapsed = time.time() - started
    print(f"Demo finished in {elapsed:.0f}s" + (f"; video: {result}" if result else ""))
