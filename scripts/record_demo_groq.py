"""Record the AgentReady gap → Jira → fix → Jira → recheck demo with live Groq calls.

Scenario: NovaPay payments-service, real Groq LLM calls (llama-3.3-70b).
Gap agent finds gaps → Jira Epic + Stories created (To Do) →
Fix agent patches files → Jira moves to Dev Complete →
Recheck validates fix → Jira moves to Accepted.

Usage:
    # First time — sign in to Jira and save the session
    python scripts/record_demo_groq.py --save-auth

    # Record the demo
    python scripts/record_demo_groq.py

    # Watch the browser while recording
    python scripts/record_demo_groq.py --headed

    # Dry-run (no audio, no video)
    python scripts/record_demo_groq.py --no-video

Output: docs/demo/agentready-groq-demo.mp4
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

# Reuse the shared infrastructure from the original demo
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.record_demo import (  # noqa: E402
    AUDIO, OVERLAY_JS, Demo, Narrator, Scene, caption_chunks, expect, mux,
)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "demo"
PORT = 8020
BASE = f"http://127.0.0.1:{PORT}"

JIRA_BASE = "https://arunksrinivas.atlassian.net"
JIRA_PROJECT = "AG"
SERVICE_ID = "payments-service"
JIRA_AUTH_FILE = ROOT / "var" / "jira_auth.json"

AGENT_TIMEOUT_MS = 600_000  # 10 minutes — Groq rate-limits, give plenty of room


# ── Helpers ──────────────────────────────────────────────────────────────────

def _api(path: str) -> dict:
    """Call the local AgentReady API and return parsed JSON."""
    url = f"{BASE}/api{path}"
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.loads(r.read())


def _wait_for_run(run_id: int, label: str) -> dict:
    """Poll until the run finishes; return the run dict."""
    for _ in range(AGENT_TIMEOUT_MS // 2000):
        run = _api(f"/agent-runs/{run_id}")
        if run["status"] not in ("running", "queued"):
            return run
        time.sleep(2)
    raise RuntimeError(f"{label} did not finish within timeout")


def _latest_run_id(service_id: str, kind: str) -> int | None:
    runs = _api(f"/services/{service_id}/agent-runs")
    for r in runs:
        if r["kind"] == kind:
            return r["id"]
    return None


def _jira_keys_from_run(run: dict) -> tuple[str | None, list[str]]:
    """Return (epic_key, [story_key, ...]) from a completed gap run."""
    outcomes = (run.get("result") or {}).get("outcomes", [])
    epic = None
    stories = []
    for o in outcomes:
        if o.get("jira_epic_key") and not epic:
            epic = o["jira_epic_key"]
        if o.get("jira_key"):
            stories.append(o["jira_key"])
    return epic, stories


# ── Jira auth ─────────────────────────────────────────────────────────────────

def save_jira_auth() -> None:
    """Open a headed browser, navigate to Jira, wait for the user to sign in, save session."""
    print("Opening Jira in a headed browser. Sign in, then press Enter here.")
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(ROOT / "var" / "jira-profile"),
            headless=False,
            viewport={"width": 1920, "height": 1080},
            args=["--window-size=1920,1080"],
        )
        page = ctx.new_page()
        page.goto(f"{JIRA_BASE}/browse/{JIRA_PROJECT}")
        input("Press Enter once you are signed in to Jira and can see the project board…")
        ctx.storage_state(path=str(JIRA_AUTH_FILE))
        ctx.close()
    print(f"Session saved to {JIRA_AUTH_FILE}")


# ── Jira navigation helpers ───────────────────────────────────────────────────

def _jira_navigate(page: Page, demo: Demo, issue_key: str, wait_text: str) -> None:
    """Navigate the page to a Jira issue and wait for it to load."""
    url = f"{JIRA_BASE}/browse/{issue_key}"
    page.goto(url, wait_until="domcontentloaded", timeout=30_000)
    page.wait_for_timeout(2000)
    # Scroll to show the issue details
    page.evaluate("() => window.scrollTo(0, 0)")
    page.wait_for_timeout(500)


def _jira_show_epic(page: Page, demo: Demo, epic_key: str) -> None:
    _jira_navigate(page, demo, epic_key, epic_key)
    # Highlight the epic key in the page
    page.evaluate("""k => {
        const el = [...document.querySelectorAll('*')].find(e => e.children.length === 0 && e.textContent.trim() === k);
        if (el) el.scrollIntoView({block: 'center'});
    }""", epic_key)
    page.wait_for_timeout(1000)


def _jira_show_story(page: Page, demo: Demo, story_key: str, expected_status: str) -> None:
    _jira_navigate(page, demo, story_key, story_key)
    page.wait_for_timeout(1500)


# ── Main demo ─────────────────────────────────────────────────────────────────

def run(args) -> Path | None:
    narrator = Narrator(args.voice, enabled=not (args.no_video or args.silent), speed=args.speed)

    # Load Jira session if available
    jira_auth = str(JIRA_AUTH_FILE) if JIRA_AUTH_FILE.exists() else None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        ctx_opts: dict = {"viewport": {"width": 1920, "height": 1080}, "color_scheme": "light"}
        if jira_auth:
            ctx_opts["storage_state"] = jira_auth
        if not args.no_video:
            ctx_opts |= {
                "record_video_dir": str(AUDIO / "video"),
                "record_video_size": {"width": 1920, "height": 1080},
            }
        ctx = browser.new_context(**ctx_opts)
        page = ctx.new_page()
        narrator.t0 = time.monotonic()
        page.set_default_timeout(30_000)
        page.goto(BASE)
        page.wait_for_selector("h1")
        d = Demo(page, narrator)
        d.install()

        # ── Opening slide ────────────────────────────────────────────────────
        d.slide(
            '<div class="kicker">NovaPay · payments-service</div>'
            '<h1>AgentReady</h1>'
            '<p class="lead">Find gaps before AI coding agents are assigned work. '
            'Fix them. Prove the fix. Close the ticket.</p>'
            '<div class="note">Live Groq calls · Real Jira lifecycle · NovaPay payments-service</div>'
        )
        with Scene(d, "This is AgentReady. It finds gaps in a service before AI coding agents "
                      "are assigned work on it, fixes those gaps, and proves the fix through "
                      "reassessment. Every step is real: live Groq calls, a real Jira project, "
                      "and the NovaPay payments service.", pad=0.5):
            pass
        d.slide(None)

        # ── Select service ───────────────────────────────────────────────────
        with Scene(d, "We start on the NovaPay payments service. This is a fictional payment "
                      "gateway — the kind of service that sits in front of Stripe or Adyen and "
                      "handles merchant-facing APIs.", pad=0.3):
            svc_select = page.locator("#service-select")
            d.point(svc_select, settle=400)
            page.select_option("#service-select", value=SERVICE_ID)
            page.wait_for_timeout(600)

        # ── Assess readiness ─────────────────────────────────────────────────
        with Scene(d, "We assess readiness. The script checks run first — seventeen checks "
                      "across eight dimensions. Then the Gap Analysis Agent reviews what "
                      "scripts cannot judge.", pad=0.4):
            d.click("#assess", settle=400)
            # Wait for checks to finish and gap agent to start
            page.wait_for_selector(".stat", timeout=60_000)

        # Wait for the gap agent to complete (this is a real Groq call — takes a few minutes)
        with Scene(d, "The Gap Analysis Agent is running now on Groq. It reads the payments "
                      "service source files, the OpenAPI contract, and the README, looking "
                      "for documentation that is wrong or missing.", pad=1.0):
            page.wait_for_selector(".running", state="detached", timeout=AGENT_TIMEOUT_MS)

        # ── Show findings ────────────────────────────────────────────────────
        d.go("#/findings", "Findings")
        page.wait_for_timeout(1000)

        with Scene(d, "The agent found gaps. Each finding has a title, a dimension, a severity, "
                      "evidence from the files it read, and a recommendation for the fix.", pad=0.5):
            # Show the first finding card
            first_finding = page.locator(".finding").first
            d.show(first_finding)

        # Retrieve Jira keys from the gap run result
        gap_run_id = _latest_run_id(SERVICE_ID, "gap")
        expect(gap_run_id is not None, "Gap run not found")
        gap_run = _wait_for_run(gap_run_id, "Gap agent")
        epic_key, story_keys = _jira_keys_from_run(gap_run)

        # ── Jira: show Epic and Story ─────────────────────────────────────────
        if epic_key:
            with Scene(d, "AgentReady created a Jira Epic for this assessment run, with one "
                          "story per finding. Each story carries the evidence and recommendation "
                          "straight from the agent.", pad=0.5):
                _jira_show_epic(page, d, epic_key)

            if story_keys:
                first_story = story_keys[0]
                with Scene(d, f"Here is the first story — status To Do, waiting for the fix "
                               f"agent to pick it up. The description contains the agent's "
                               f"evidence: the exact file and the offending line.", pad=0.5):
                    _jira_show_story(page, d, first_story, "To Do")

        # ── Back to AgentReady for fix ───────────────────────────────────────
        with Scene(d, "Back in AgentReady. We run the Fix Agent, which reads the evidence "
                      "files and writes a targeted, minimal change.", pad=0.3):
            page.goto(f"{BASE}/#/findings", wait_until="domcontentloaded")
            page.wait_for_selector("h1:has-text('Findings')")
            d.install()
            page.wait_for_timeout(800)
            d.click("#run-fix", settle=400)

        # Wait for fix agent to complete
        with Scene(d, "The fix agent is working. It has access to the files in the payments "
                      "service repository. It reads before it writes, and changes only what "
                      "the finding says is wrong.", pad=1.0):
            page.wait_for_selector(".running", state="detached", timeout=AGENT_TIMEOUT_MS)

        # Retrieve fix run result
        fix_run_id = _latest_run_id(SERVICE_ID, "fix")
        expect(fix_run_id is not None, "Fix run not found")
        fix_run = _wait_for_run(fix_run_id, "Fix agent")

        with Scene(d, "The fix is applied. The diff shows exactly what changed — in this case "
                      "the OpenAPI contract now documents the missing response code.", pad=0.5):
            # Show diff if visible
            diff_el = page.locator(".diff").first
            if diff_el.is_visible():
                d.show(diff_el)
            else:
                page.wait_for_timeout(1000)

        # ── Jira: show Dev Complete ───────────────────────────────────────────
        if story_keys:
            with Scene(d, "AgentReady moved the Jira story to Dev Complete and posted the "
                          "diff as a comment. The team can review the change before the "
                          "recheck runs.", pad=0.5):
                _jira_show_story(page, d, story_keys[0], "Dev Complete")
                # Try to scroll to the comment
                page.evaluate("""() => {
                    const els = [...document.querySelectorAll('[data-testid="comment-container"]')];
                    if (els.length) els[els.length - 1].scrollIntoView({block: 'center'});
                }""")
                page.wait_for_timeout(1500)

        # ── Back to AgentReady for recheck ───────────────────────────────────
        with Scene(d, "Back to AgentReady. The recheck runs the same gap analysis, but only "
                      "on the findings that have been fixed. A finding closes only when "
                      "reassessment confirms the gap is gone.", pad=0.3):
            page.goto(f"{BASE}/", wait_until="domcontentloaded")
            page.wait_for_selector("h1")
            d.install()
            page.wait_for_timeout(600)
            d.click("#reassess", settle=400)

        # Wait for recheck to complete
        with Scene(d, "The recheck agent is reading the same files the fix agent changed. "
                      "If the gap is gone it closes the finding. If not, it reopens it and "
                      "tells the team.", pad=1.0):
            page.wait_for_selector(".running", state="detached", timeout=AGENT_TIMEOUT_MS)

        # ── Show closed findings ─────────────────────────────────────────────
        d.go("#/findings", "Findings")
        page.wait_for_timeout(800)
        with Scene(d, "The finding is closed. Reassessment confirmed the fix. The team did "
                      "not close it themselves — AgentReady did, by checking the files.", pad=0.5):
            closed_section = page.locator("section", has_text="Closed").first
            if closed_section.is_visible():
                d.show(closed_section)

        # ── Jira: show Accepted ───────────────────────────────────────────────
        if story_keys:
            with Scene(d, "In Jira, the story is now Accepted. The lifecycle ran without "
                          "anyone moving the ticket manually — gap found, story opened, "
                          "fix applied, recheck passed, story closed.", pad=0.6):
                _jira_show_story(page, d, story_keys[0], "Accepted")

        # ── Closing slide ─────────────────────────────────────────────────────
        d.slide(
            '<div class="kicker">AgentReady</div>'
            '<h2>Gap found. Jira raised. Fix applied. Recheck passed. Ticket closed.</h2>'
            '<ul>'
            '<li>Gap agent runs on <b>Groq</b> — real model, real files</li>'
            '<li>Jira lifecycle is <b>fully automated</b> — no manual transitions</li>'
            '<li>Fix is <b>minimal and targeted</b> — only what the finding said</li>'
            '<li>Closed by <b>reassessment</b>, not by the team marking it done</li>'
            '</ul>'
            '<div class="note">Early prototype · NovaPay payments-service · '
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
    ap.add_argument("--save-auth", action="store_true", help="sign in to Jira and save session")
    ap.add_argument("--voice", default="en_GB-cori-high")
    ap.add_argument("--speed", type=float, default=0.95, help="Piper length_scale (>1 is slower)")
    a = ap.parse_args()

    if a.save_auth:
        save_jira_auth()
        sys.exit(0)

    if not JIRA_AUTH_FILE.exists():
        print("No Jira session found. Run with --save-auth first to sign in.")
        print("  python scripts/record_demo_groq.py --save-auth")
        sys.exit(1)

    started = time.time()
    app_server = start_server()
    try:
        result = run(a)
    finally:
        app_server.terminate()
    elapsed = time.time() - started
    print(f"Demo finished in {elapsed:.0f}s" + (f"; video: {result}" if result else ""))
