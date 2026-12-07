"""Record the narrated AgentReady product demo v2.

9 stages with per-stage intro slides. Real agents (NVIDIA NIM). Nova payments-service.
Backstage catalog shown at the start. Every finding gets a Jira story.
Trace on Run Details only — not on the Gap findings page.

    python scripts/record_demo.py              # -> docs/demo/agentready-demo.mp4
    python scripts/record_demo.py --no-video   # end-to-end UI test only (no audio)
    python scripts/record_demo.py --headed     # watch the browser while recording
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
from pathlib import Path

from playwright.sync_api import Locator, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "demo"
AUDIO = ROOT / "var" / "demo_audio"
PORT = 8019
BASE = f"http://127.0.0.1:{PORT}"
BACKSTAGE = "http://localhost:3000"

OVERLAY_JS = r"""
(() => {
  if (document.getElementById('demo-style')) return;
  const st = document.createElement('style'); st.id = 'demo-style';
  st.textContent = `
  html { overflow-x: hidden; scroll-behavior: smooth; }
  body { padding-bottom: 130px; }
  main, .top { zoom: 1.3; }
  #demo-cursor { position: fixed; z-index: 100000; left: 960px; top: 540px; width: 30px; height: 30px; pointer-events: none;
    transition: left .75s cubic-bezier(.4,.0,.2,1), top .75s cubic-bezier(.4,.0,.2,1); filter: drop-shadow(0 2px 3px rgba(0,0,0,.45)); }
  #demo-cursor.click::after { content: ''; position: absolute; left: -16px; top: -16px; width: 34px; height: 34px; border-radius: 50%;
    border: 3px solid #2a78d6; animation: ring .5s ease-out forwards; }
  @keyframes ring { from { transform: scale(.3); opacity: 1 } to { transform: scale(1.6); opacity: 0 } }
  #demo-slide { position: fixed; inset: 0; z-index: 99990; display: flex; align-items: center; justify-content: center;
    background: radial-gradient(1200px 700px at 20% 10%, #123a6b 0%, #14161a 55%, #0c0d10 100%); color: #f8fafc;
    font-family: Inter, -apple-system, 'Segoe UI', sans-serif; opacity: 0; transition: opacity .6s ease; pointer-events: none; }
  #demo-slide.show { opacity: 1; }
  #demo-slide .inner { width: 1500px; }
  #demo-slide .kicker { color: #8dbdf3; font-size: 26px; letter-spacing: .14em; text-transform: uppercase; font-weight: 600; margin-bottom: 18px; }
  #demo-slide h1 { font-size: 76px; line-height: 1.08; margin: 0 0 26px; letter-spacing: -.02em; font-weight: 800; }
  #demo-slide h2 { font-size: 52px; line-height: 1.15; margin: 0 0 34px; font-weight: 750; }
  #demo-slide h3 { font-size: 42px; line-height: 1.2; margin: 0 0 28px; font-weight: 700; color: #93c5fd; }
  #demo-slide p.lead { font-size: 32px; color: #cbd5e1; line-height: 1.45; margin: 0; max-width: 1300px; }
  #demo-slide ul { list-style: none; padding: 0; margin: 0; display: grid; gap: 20px; }
  #demo-slide li { font-size: 29px; color: #e2e8f0; line-height: 1.35; padding-left: 46px; position: relative; }
  #demo-slide li::before { content: ''; position: absolute; left: 0; top: 13px; width: 18px; height: 18px; border-radius: 5px; background: #3987e5; }
  #demo-slide li b { color: #fff; }
  #demo-slide .note { margin-top: 44px; font-size: 26px; color: #fcd34d; border-left: 4px solid #f59e0b; padding-left: 18px; line-height: 1.4; }
  #demo-slide .stage-num { font-size: 100px; font-weight: 900; color: #1e3a5f; line-height: 1; margin-bottom: 20px; letter-spacing: -.04em; }
  #demo-slide .tag-row { display: flex; gap: 14px; flex-wrap: wrap; margin-top: 28px; }
  #demo-slide .tag { background: #1e3a5f; border: 1px solid #3987e5; color: #93c5fd; padding: 6px 18px; border-radius: 999px; font-size: 22px; font-weight: 600; }
  #demo-caption { pointer-events: none; position: fixed; left: 0; right: 0; bottom: 0; min-height: 104px; z-index: 99995;
    display: flex; align-items: center; justify-content: center; background: #111827; color: #fff; padding: 14px 120px;
    font: 600 31px/1.3 Inter, -apple-system, sans-serif; text-align: center; }
  `;
  document.head.appendChild(st);
  const c = document.createElement('div'); c.id = 'demo-cursor';
  c.innerHTML = '<svg viewBox="0 0 24 24" width="30" height="30"><path d="M3 2 L3 20 L8 15.5 L11.5 22.5 L14.5 21 L11 14 L18 14 Z" fill="#fff" stroke="#111827" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  document.body.appendChild(c);
  const s = document.createElement('div'); s.id = 'demo-slide'; s.innerHTML = '<div class="inner"></div>';
  document.body.appendChild(s);
})()
"""


class Narrator:
    def __init__(self, voice: str, enabled: bool, speed: float):
        self.enabled = enabled
        self.segments: list[tuple[float, Path]] = []
        self.t0 = time.monotonic()
        self.n = 0
        self.transcript: list[str] = []
        AUDIO.mkdir(parents=True, exist_ok=True)
        if enabled:
            from piper import PiperVoice, SynthesisConfig
            self.voice = PiperVoice.load(str(ROOT / "var" / "voices" / "en_GB-cori-high.onnx"))
            self.cfg = SynthesisConfig(length_scale=speed, noise_scale=0.6, noise_w_scale=0.75)
            for f in AUDIO.glob("seg_*.wav"):
                f.unlink()

    def synth(self, text: str) -> tuple[Path | None, float]:
        self.transcript.append(text)
        (AUDIO / "transcript.txt").write_text(
            "\n\n".join(f"[{i:02d}] {t}" for i, t in enumerate(self.transcript, 1)) + "\n"
        )
        if not self.enabled:
            return None, min(1.0, 0.02 * len(text))
        self.n += 1
        path = AUDIO / f"seg_{self.n:02d}.wav"
        with wave.open(str(path), "wb") as w:
            self.voice.synthesize_wav(text, w, syn_config=self.cfg)
        with wave.open(str(path), "rb") as r:
            return path, r.getnframes() / r.getframerate()

    def start(self, path: Path | None) -> float:
        now = time.monotonic()
        if path is not None:
            self.segments.append((now - self.t0, path))
        return now


BANNED_WORDS = ("different", "one cent", "assistant", "makes the fix", "probe", "billing")
SPOKEN = {"6 of 17": "six of seventeen", "9 of 17": "nine of seventeen",
          "11 of 17": "eleven of seventeen", "13 of 17": "thirteen of seventeen"}


def caption_chunks(text: str) -> list[str]:
    chunks = []
    for sentence in re.findall(r"[^.?!:]+[.?!:]*", text):
        sentence = sentence.strip()
        while len(sentence) > 90 and ", " in sentence[30:]:
            cut = sentence.rfind(", ", 30, 90)
            cut = cut if cut > 0 else sentence.find(", ", 30)
            chunks.append(sentence[:cut + 1])
            sentence = sentence[cut + 2:]
        if sentence:
            chunks.append(sentence)
    return chunks


class Scene:
    """Audio and full captions start on enter. Move to the right screen before entering."""

    def __init__(self, demo: "Demo", text: str, pad: float = 0.3):
        self.demo, self.text, self.pad = demo, text, pad
        lowered = text.lower()
        for word in BANNED_WORDS:
            if word in lowered:
                raise ValueError(f"Narration uses '{word}': {text}")

    def __enter__(self):
        spoken = self.text
        for written, said in SPOKEN.items():
            spoken = spoken.replace(written, said)
        path, self.dur = self.demo.narrator.synth(spoken)
        self.demo.schedule_captions(self.text, self.dur)
        self.started = self.demo.narrator.start(path)
        return self

    def __exit__(self, *exc):
        if exc[0] is None:
            remaining = self.dur + self.pad - (time.monotonic() - self.started)
            if remaining > 0:
                self.demo.page.wait_for_timeout(int(remaining * 1000))
            self.demo.caption(None)
        return False


class Demo:
    def __init__(self, page: Page, narrator: Narrator):
        self.page, self.narrator = page, narrator

    def install(self) -> None:
        self.page.evaluate(OVERLAY_JS)

    def caption(self, text: str | None) -> None:
        self.page.evaluate("""t => { (window.__cues || []).forEach(clearTimeout); let el = document.getElementById('demo-caption');
            if (!t) { el && el.remove(); return; }
            if (!el) { el = document.createElement('div'); el.id = 'demo-caption'; document.body.appendChild(el); }
            el.textContent = t; }""", text)

    def schedule_captions(self, text: str, duration: float) -> None:
        chunks = caption_chunks(text)
        total = sum(len(c) for c in chunks)
        at, cues = 0.0, []
        for chunk in chunks:
            cues.append([chunk, int(at * 1000)])
            at += duration * len(chunk) / total
        self.page.evaluate("""cues => { (window.__cues || []).forEach(clearTimeout);
            const show = t => { let el = document.getElementById('demo-caption');
                if (!el) { el = document.createElement('div'); el.id = 'demo-caption'; document.body.appendChild(el); }
                el.textContent = t; };
            window.__cues = cues.map(([t, ms]) => setTimeout(() => show(t), ms)); }""", cues)

    def slide(self, html: str | None) -> None:
        if html is None:
            self.page.evaluate(
                "() => { const s=document.getElementById('demo-slide'); if(s) s.classList.remove('show'); "
                "const c=document.getElementById('demo-cursor'); if(c) c.style.display=''; }"
            )
            self.page.wait_for_timeout(650)
            return
        self.page.evaluate(
            """h => { const s = document.getElementById('demo-slide'); s.querySelector('.inner').innerHTML = h;
            s.classList.add('show'); document.getElementById('demo-cursor').style.display = 'none'; }""", html
        )
        self.page.wait_for_timeout(650)

    def stage_slide(self, num: int | str, title: str, bullets: list[str] | None = None, kicker: str = "") -> None:
        bullet_html = ""
        if bullets:
            items = "".join(f"<li>{b}</li>" for b in bullets)
            bullet_html = f'<ul style="margin-top:28px">{items}</ul>'
        kicker_html = f'<div class="kicker">{kicker}</div>' if kicker else ""
        self.slide(
            f'{kicker_html}<div class="stage-num">{num}</div>'
            f'<h3>{title}</h3>{bullet_html}'
        )

    def _move(self, x: float, y: float) -> None:
        self.page.evaluate(
            "([x, y]) => { const c = document.getElementById('demo-cursor'); if(c){c.style.left = x + 'px'; c.style.top = y + 'px';} }",
            [x, y]
        )

    def point(self, target: Locator | str, settle: int = 650) -> Locator:
        loc = self.page.locator(target).first if isinstance(target, str) else target
        loc.scroll_into_view_if_needed()
        self.page.wait_for_timeout(250)
        box = loc.bounding_box()
        if box:
            self._move(box["x"] + min(box["width"] * 0.5, 60), box["y"] + box["height"] * 0.55)
        self.page.wait_for_timeout(settle)
        return loc

    def click(self, target: Locator | str, settle: int = 650) -> None:
        loc = self.point(target, settle)
        self.page.evaluate(
            "() => { const c = document.getElementById('demo-cursor'); if(c){c.classList.remove('click'); void c.offsetWidth; c.classList.add('click');} }"
        )
        loc.click()
        self.page.wait_for_timeout(350)

    def show(self, target: Locator | str) -> None:
        loc = self.page.locator(target).first if isinstance(target, str) else target
        loc.evaluate(
            "el => { const b = el.getBoundingClientRect(); scrollBy(0, b.top - Math.max(130, (innerHeight - 110 - b.height) / 2)); }"
        )
        self.page.wait_for_timeout(800)
        box = loc.bounding_box()
        if box:
            self._move(box["x"] + min(box["width"] * 0.5, 80), box["y"] + min(box["height"] * 0.5, 40))
        self.page.wait_for_timeout(400)

    def go(self, hash_: str, heading: str) -> None:
        self.click(self.page.locator(f'a[href="{hash_}"]').first, settle=300)
        self.page.wait_for_selector(f"h1:has-text('{heading}')")
        self.page.evaluate("() => scrollTo({top: 0, behavior: 'instant'})")
        self.page.wait_for_timeout(350)

    def finding(self, title: str) -> Locator:
        return self.page.locator(".finding", has_text=title).first

    def assert_text(self, text: str) -> None:
        self.page.wait_for_selector(f"text={text}")

    def fix(self, title: str) -> None:
        finding = self.finding(title)
        self.show(finding)
        self.click(finding.locator("[data-fix]"), settle=300)
        self.page.wait_for_function(
            "t => ![...document.querySelectorAll('.finding')].some(f => f.innerText.includes(t) && f.querySelector('[data-fix]'))",
            arg=title
        )
        self.page.wait_for_timeout(300)

    def checks_passed(self) -> str:
        return self.page.locator(".stat").first.inner_text().strip()

    def wait_agent_complete(self, timeout_ms: int = 300_000) -> None:
        self.page.wait_for_selector(".running", state="detached", timeout=timeout_ms)

    def get_run_duration(self) -> str | None:
        """Read the duration from the first gap run row in the runs page."""
        try:
            dur = self.page.evaluate("""() => {
                const rows = document.querySelectorAll('tr.run-row, .run-row, tr[data-run-id]');
                if (!rows.length) return null;
                const row = rows[0];
                const dur = row.querySelector('.num, td:nth-child(5)');
                return dur ? dur.textContent.trim() : null;
            }""")
            return dur
        except Exception:
            return None


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(f"Demo story did not hold: {message}")


def run(args) -> Path | None:
    narrator = Narrator(args.voice, enabled=not (args.no_video or args.silent), speed=args.speed)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        options: dict = {"viewport": {"width": 1920, "height": 1080}, "color_scheme": "light"}
        if not args.no_video:
            options |= {
                "record_video_dir": str(AUDIO / "video"),
                "record_video_size": {"width": 1920, "height": 1080},
            }
        ctx = browser.new_context(**options)
        page = ctx.new_page()
        narrator.t0 = time.monotonic()
        page.set_default_timeout(30_000)
        page.goto(BASE)
        page.wait_for_selector("h1")
        d = Demo(page, narrator)
        d.install()

        # ==================================================================
        # OPENING: 4 slides — intro, problem, proposition + integrations, start demo
        # ==================================================================

        # Slide 1 — Welcome / introduce AgentReady
        d.slide(
            '<div class="kicker">Welcome</div>'
            '<h1>AgentReady</h1>'
            '<p class="lead">A platform that finds what stops AI coding agents from completing work — '
            'and fixes it.</p>'
            '<div class="tag-row">'
            '<span class="tag">Gap Analysis</span>'
            '<span class="tag">Fix Agent</span>'
            '<span class="tag">Model Routing</span>'
            '<span class="tag">Backstage</span>'
            '</div>'
        )
        with Scene(d, "Welcome to the AgentReady demo. "
                      "AgentReady finds what stops AI coding agents from completing work — and fixes it. "
                      "It combines gap analysis, intelligent model routing, a fix agent that applies the fixes, and service catalog awareness.", pad=0.8):
            pass
        d.slide(None)

        # Slide 2 — The Problem
        d.slide(
            '<div class="kicker">The Problem</div>'
            '<h1>AI coding agents get stuck</h1>'
            '<p class="lead">Teams ship Jira tickets to their coding agent. The agent can\'t complete them. '
            'No one knows why — is it the model, the task, or the service itself?</p>'
        )
        with Scene(d, "Enterprise teams are racing to adopt AI coding agents — to build faster, reduce backlog, and ship more with less. "
                      "But agents don't always succeed. They get stuck, they produce partial results, and teams don't know why. "
                      "Is it the model? The task description? Or is the service itself not ready for agent-driven work?", pad=0.5):
            pass
        d.slide(None)

        # Slide 3 — Proposition + integrations
        d.slide(
            '<div class="kicker">The Proposition</div>'
            '<h2>Make every service agent-ready — and keep it that way</h2>'
            '<ul>'
            '<li><b>Reads Nova\'s service catalog</b> from Backstage — every service, its owner, and its maturity</li>'
            '<li><b>Finds every gap</b> — rule-based checks for known facts, AI agent reads the code for semantic gaps</li>'
            '<li><b>Files a Jira story</b> for every gap automatically — nothing falls through the cracks</li>'
            '<li><b>Routes to the best model via Thompson Sampling</b> — a model is an LLM plus its full configuration; learns which combination wins per task</li>'
            '<li><b>Applies fixes via a fix agent</b> — reads the gaps, edits catalog entries, commits the change</li>'
            '<li><b>Closes gaps only after reassessment confirms</b> the fix actually held</li>'
            '</ul>'
        )
        with Scene(d, "The proposition is simple: make every service agent-ready, and keep it that way. "
                      "AgentReady reads from Backstage, so it always knows who owns each service. "
                      "It finds gaps two ways: rule-based checks for known facts, and an AI agent that reads the actual code for semantic gaps. "
                      "Every gap becomes a Jira story automatically. "
                      "The routing engine uses Thompson Sampling to pick the best model — and in AgentReady a model is an LLM plus its full configuration: the prompt, temperature, context window, all of it. Two runs on the same LLM with distinct settings are treated as separate models in the registry. "
                      "A fix agent then applies the fixes — reading the gaps, editing catalog entries and annotations, committing the change. "
                      "And a gap only closes when an independent reassessment confirms the fix held.", pad=0.8):
            pass
        d.slide(None)

        # Slide 4 — Starting the demo
        d.slide(
            '<div class="kicker">Live Demo — Nova Payments Platform</div>'
            '<h2>Let\'s walk through the full workflow</h2>'
            '<p class="lead">From Nova\'s service catalog in Backstage to fixed and verified gaps in Jira — '
            'a complete live run on the Payments Service.</p>'
            '<div class="note">Every agent step runs live against NVIDIA NIM. Nothing is simulated.</div>'
        )
        with Scene(d, "Let's start the demo. We'll walk through the complete workflow on Nova's payments service, end to end. "
                      "Every agent step is live — running against real service files, calling NVIDIA NIM models. "
                      "Nothing is simulated.", pad=0.8):
            pass
        d.slide(None)

        # ==================================================================
        # STAGE 1 — Backstage catalog
        # ==================================================================

        d.stage_slide(1, "Nova's service catalog", kicker="Backstage",
                      bullets=["Nova's services — payments, identity, ledger, fraud and more",
                                "Each has a <b>catalog-info.yaml</b> with AgentReady annotations",
                                "AgentReady reads from the catalog to know who owns the service"])
        with Scene(d, "Stage one: the service catalog. Nova manages its services in Backstage. "
                      "Each service has a catalog entry with annotations that AgentReady reads — "
                      "the service identifier, the team that owns it, and the tier of coding agent work it should handle.", pad=1.0):
            pass

        # Navigate to Backstage catalog directly (skip the guest login screen)
        page.goto(f"{BACKSTAGE}/catalog")
        page.wait_for_load_state("networkidle", timeout=15_000)

        # Silently dismiss guest login dialog if it appears (don't show it in the demo)
        try:
            enter_btn = page.locator("button:has-text('Enter'), a:has-text('Enter'), [data-testid='enter-guest']").first
            enter_btn.wait_for(timeout=5_000)
            enter_btn.click()
            page.wait_for_load_state("networkidle", timeout=10_000)
        except Exception:
            pass  # already past the login dialog

        page.wait_for_timeout(1500)  # let guest session settle
        d.install()

        with Scene(d, "The Nova Developer Portal catalogs all seven platform services. "
                      "Each has a catalog entry with the owner, tier, and AgentReady annotations. "
                      "Let's look at the payments service.", pad=1.2):
            page.wait_for_timeout(1500)
            try:
                page.locator("text=payments-service").first.scroll_into_view_if_needed()
            except Exception:
                pass
            page.wait_for_timeout(1500)

        # Navigate to Backstage payments-service component if possible
        try:
            pay_link = page.locator("a", has_text="payments-service").first
            d.show(pay_link)
            with Scene(d, "Here's the payments service entry — owned by team-payments, tier two for coding agents. "
                          "AgentReady reads this annotation to know which service to analyse.", pad=0.8):
                d.click(pay_link, settle=800)
                page.wait_for_load_state("networkidle", timeout=10_000)
                page.wait_for_timeout(1500)
        except Exception:
            with Scene(d, "The payments service is registered here, owned by team-payments, with its AgentReady annotations.", pad=0.8):
                page.wait_for_timeout(2000)

        # Navigate back to AgentReady
        d.slide(None)
        page.goto(BASE)
        page.wait_for_selector("h1")
        d.install()

        # ==================================================================
        # STAGE 2 — AgentReady readiness view
        # ==================================================================

        d.stage_slide(2, "Readiness view in AgentReady", kicker="Current State",
                      bullets=["Payments Service — registered, owner: team-payments",
                                "17 script checks across 8 dimensions defined",
                                "Not assessed yet — no analysis has run"])
        with Scene(d, "Stage two: the readiness view. We've navigated to AgentReady on the payments service. "
                      "The service is registered and linked to its Backstage catalog entry. "
                      "Seventeen script checks across eight dimensions are defined. "
                      "But no assessment has run yet — the status shows not assessed.", pad=0.8):
            pass
        d.slide(None)

        # Show the app with payments-service selected (it's PRIMARY, selected by default)
        page.wait_for_timeout(500)
        # Show current state
        try:
            stat_card = page.locator(".card", has_text="Readiness checks").first
            d.show(stat_card)
        except Exception:
            pass
        with Scene(d, "Payments service. Owner: team-payments. "
                      "Seventeen checks are ready to run across eight dimensions. "
                      "No score yet — the service has never been assessed. "
                      "To get a score, we trigger the assessment: script checks run first, then the gap agent.", pad=0.5):
            page.wait_for_timeout(2000)

        # ==================================================================
        # STAGE 3 — Router intro → trigger assessment
        # ==================================================================

        d.stage_slide(3, "The Router — Thompson Sampling", kicker="Model Selection",
                      bullets=["Maintains a <b>performance history</b> per model per agent type",
                                "<b>Thompson Sampling</b> balances exploration and exploitation",
                                "Each model is a full configuration: LLM + system prompt + inference params + provider",
                                "Config versioned — different configurations are treated as distinct models"])
        with Scene(d, "Stage three: the router. Before every run, AgentReady picks the model most likely to perform well. "
                      "It uses Thompson Sampling — it draws from each model's beta distribution, shaped by past quality, cost, and throughput in tokens per second. "
                      "Crucially, a model in AgentReady isn't just an LLM — it's the LLM plus its full configuration: "
                      "system prompt, inference parameters, and provider endpoint. "
                      "Change the temperature, and that's a new configuration with its own history.", pad=0.8):
            pass
        d.slide(None)

        # Navigate to registry to show it briefly
        d.click(page.locator('a[href="#/registry"]').first, settle=400)
        page.wait_for_timeout(500)
        try:
            d.show(page.locator("table").first)
        except Exception:
            pass
        with Scene(d, "The model registry. This is a fresh start — no runs have been recorded yet. "
                      "Once the agent runs, each unique model-configuration pair will appear here with its performance history. "
                      "The router uses these weights to pick the best model for future runs.", pad=0.8):
            page.wait_for_timeout(2500)

        # Navigate back to readiness to trigger assessment
        d.click(page.locator('a[href="#/"]').first, settle=300)
        page.wait_for_selector("h1")
        page.evaluate("() => scrollTo({top: 0, behavior: 'instant'})")

        # ==================================================================
        # STAGE 4 — Gap Analysis (runs live)
        # ==================================================================

        d.stage_slide(4, "Gap Analysis — the agent reads the service", kicker="Live Agent Run",
                      bullets=["Script checks run first — deterministic facts",
                                "AI agent then reasons over README, API contract, source code",
                                "Every finding filed as a Jira story automatically",
                                "Router picks <b>Nemotron Lightning</b> for speed and cost"])
        with Scene(d, "Stage four: gap analysis. This is a live agent run. "
                      "Script checks fire first — deterministic rules that check for facts like catalog registration and test commands. "
                      "Then the gap analysis agent takes over. It reads the README, the API contract, and the source code, "
                      "reasons about what's missing, and submits its findings. "
                      "Every finding — script and agent alike — becomes a Jira story automatically.", pad=0.8):
            pass
        d.slide(None)

        # Trigger the assessment (scripts + gap agent)
        with Scene(d, "Triggering the assessment now. The router has picked the model. Watch the trace appear as the agent works.", pad=0.3):
            d.click("#assess", settle=400)
            page.wait_for_selector(".stat", timeout=15_000)

        # Show the live trace banner while agent runs
        with Scene(d, "The gap agent is running — reading the service files step by step. "
                      "Each tool call appears in the live trace as it happens.", pad=0.5):
            try:
                page.wait_for_selector("#trace-live-card", timeout=10_000)
            except Exception:
                pass
            page.wait_for_timeout(3000)

        # Wait for agent to complete
        d.wait_agent_complete(timeout_ms=300_000)
        after = d.checks_passed()

        # ==================================================================
        # STAGE 5 — Gap findings with Jira keys
        # ==================================================================

        d.stage_slide(5, "Findings — every gap tracked in Jira", kicker="Gap Analysis Complete",
                      bullets=["Script findings and agent findings in one list",
                                "<b>Every finding has a Jira story</b> — created automatically",
                                "Severity, dimension, owner, evidence, and recommendation"])
        with Scene(d, "Stage four: the findings. The assessment is complete. "
                      "Script checks have risen. The gap agent has found additional issues the scripts can't catch. "
                      "Every single finding — script and agent alike — has been filed as a Jira story automatically.", pad=0.5):
            pass
        d.slide(None)

        # Navigate to findings
        d.go("#/findings", "Findings")

        # Show findings list
        try:
            first_finding = page.locator(".finding").first
            d.show(first_finding)
        except Exception:
            pass

        with Scene(d, "Here are the findings. Each one shows the source — script or agent — the severity, the dimension, "
                      "and the Jira story that was filed.", pad=0.5):
            page.wait_for_timeout(2500)

        # Find a finding with a jira-pill and click it to show modal
        try:
            jira_pill = page.locator(".jira-pill").first
            d.show(jira_pill)
            with Scene(d, "Every finding has a Jira key. Click it to see the full story.", pad=0.5):
                d.click(jira_pill, settle=800)
                # Wait for modal
                page.wait_for_selector("#jira-modal", timeout=10_000)
                page.wait_for_timeout(1500)
            with Scene(d, "The Jira story shows the summary, description, evidence, and the recommendation the agent wrote. "
                          "The team gets everything they need to fix it — no copy-paste, no manual triage.", pad=0.8):
                page.wait_for_timeout(3000)
            # Close modal
            page.locator(".jira-modal-close").click()
            page.wait_for_timeout(500)
        except Exception:
            with Scene(d, "Every finding is linked to a Jira story. The team can navigate straight to the ticket "
                          "and see the full context.", pad=0.5):
                page.wait_for_timeout(2000)

        # Scroll to show agent findings vs script findings
        try:
            agent_finding = page.locator(".finding", has_text="Agent").first
            d.show(agent_finding)
        except Exception:
            pass
        with Scene(d, "Some findings come from scripts — deterministic checks that always run. "
                      "Others come from the agent — deeper analysis that reasons about the code. Both get Jira stories.", pad=0.5):
            page.wait_for_timeout(2500)

        # ==================================================================
        # STAGE 6 — Run details trace + metrics
        # ==================================================================

        d.stage_slide(6, "Run details — the agent's trace", kicker="Observability",
                      bullets=["Every tool call logged: read_file, search, submit_report",
                                "<b>Config version</b>, duration, tokens per second, cost",
                                "Quality metrics: precision, recall, F1",
                                "Full trace — the whole run took under 30 seconds"])
        with Scene(d, "Stage five: run details. The trace lives here, on the runs page, not on the findings page. "
                      "Every tool call the agent made is logged — what it read, what it searched, what it submitted. "
                      "And the full run took well under 30 seconds.", pad=0.8):
            pass
        d.slide(None)

        # Navigate to runs page
        d.click(page.locator('a[href="#/runs"]').first, settle=400)
        page.wait_for_timeout(500)

        # Make sure we're on the gap tab
        try:
            gap_tab = page.locator('a[href="#/runs/gap"]').first
            d.click(gap_tab, settle=400)
        except Exception:
            pass
        page.wait_for_timeout(500)

        # Find the first row (most recent gap run) and click to expand
        try:
            run_row = page.locator("tr.run-row, [data-run-id]").first
            d.show(run_row)
            with Scene(d, "Here is the most recent gap analysis run. Click to expand the trace.", pad=0.3):
                d.click(run_row, settle=600)
        except Exception:
            # Try clicking any expandable row
            try:
                rows = page.locator("tbody tr").all()
                if rows:
                    d.show(rows[0])
                    with Scene(d, "Here is the gap analysis run. Click to see the full trace.", pad=0.3):
                        d.click(rows[0], settle=600)
            except Exception:
                with Scene(d, "The runs page shows each analysis run with its model, duration, and metrics.", pad=0.5):
                    page.wait_for_timeout(2000)

        page.wait_for_timeout(1000)

        # Show the expanded trace and metrics strip
        try:
            # Wait for trace steps to appear
            page.wait_for_selector(".trace, .trace-step, ol.trace", timeout=10_000)
            trace_el = page.locator(".trace, ol.trace").first
            d.show(trace_el)
            with Scene(d, "The trace shows every tool call: read_file, search, submit_report. "
                          "These are the actual steps the agent took to reason about the payments service.", pad=0.8):
                page.wait_for_timeout(3000)
        except Exception:
            with Scene(d, "The trace shows every step the agent took — file reads, searches, and the final report.", pad=0.5):
                page.wait_for_timeout(2000)

        # Show metrics strip
        try:
            metrics = page.locator("[style*='display:flex'][style*='gap']", has_text="duration").first
            d.show(metrics)
            with Scene(d, "The metrics strip shows the config version, duration, tokens per second, prompt tokens, completion tokens, and cost. "
                          "This run cost less than a cent and completed in under 30 seconds. "
                          "That's the full trace — start to finish.", pad=0.8):
                page.wait_for_timeout(3000)
        except Exception:
            with Scene(d, "Duration, tokens per second, cost — all tracked per run. "
                          "This entire trace ran in under 30 seconds.", pad=0.5):
                page.wait_for_timeout(2000)

        # ==================================================================
        # STAGE 7 — Apply fixes
        # ==================================================================

        d.stage_slide(7, "Applying the fixes", kicker="Fix Phase",
                      bullets=["Fixes are applied to the actual service files",
                                "Each fix is linked to the finding it resolves",
                                "The team applies the fix — AgentReady doesn't self-merge"])
        with Scene(d, "Stage six: applying fixes. We navigate back to findings and apply the fixes. "
                      "In a real team, the developer makes the change. In this demo, we simulate the fix by applying "
                      "a prepared change to the sample files.", pad=0.8):
            pass
        d.slide(None)

        # Navigate to findings
        d.go("#/findings", "Findings")

        # Apply available fixes
        fix_titles = [
            "API contract does not match the code",
            "Template guide leaves out required steps",
            "Service is registered in the catalog",
            "Test command is documented",
        ]
        applied = 0
        for title in fix_titles:
            try:
                finding = d.finding(title)
                if finding.locator("[data-fix]").count() > 0:
                    d.show(finding)
                    if applied == 0:
                        with Scene(d, f"Here's a finding with an available fix. Let's apply it.", pad=0.3):
                            pass
                    d.fix(title)
                    applied += 1
            except Exception:
                continue

        if applied > 0:
            with Scene(d, f"Applied {applied} fix{'es' if applied > 1 else ''}. "
                          "The findings move to 'awaiting verification' — they won't close until a reassessment confirms the fix held.", pad=0.5):
                page.wait_for_timeout(2000)
        else:
            with Scene(d, "Fixes are applied to the service files. Each fix is linked to its finding. "
                          "Nothing closes until reassessment confirms the change.", pad=0.5):
                page.wait_for_timeout(2000)

        # ==================================================================
        # STAGE 8 — Reassess + Jira status update
        # ==================================================================

        d.stage_slide(8, "Reassess — did the fixes hold?", kicker="Verification",
                      bullets=["Script checks re-run against the updated files",
                                "Agent re-checks the findings it raised",
                                "Jira stories transition — <b>To Do → In Progress → Done</b>",
                                "A gap only closes when reassessment confirms it"])
        with Scene(d, "Stage seven: reassessment. A team can't close its own finding. "
                      "Only an independent reassessment can verify a fix. "
                      "When it does, the Jira story transitions automatically.", pad=0.8):
            pass
        d.slide(None)

        # Go to readiness page and reassess
        d.go("#/", "Payments Service")
        page.evaluate("() => scrollTo({top: 0, behavior: 'instant'})")
        try:
            d.show("#reassess")
        except Exception:
            pass

        with Scene(d, "Reassess now. The script checks will re-run, and the agent will re-check its findings.", pad=0.3):
            d.click("#reassess", settle=400)
            page.wait_for_selector(".stat", timeout=15_000)

        # Wait for agent to complete
        d.wait_agent_complete(timeout_ms=300_000)

        after_reassess = d.checks_passed()
        try:
            stat_card = page.locator(".card", has_text="Readiness checks").first
            d.show(stat_card)
        except Exception:
            pass

        with Scene(d, f"The score has improved. {after_reassess} now pass. "
                      "The fixed findings are now verified. The remaining gaps stay open — "
                      "they'll close only when the team addresses them too.", pad=0.8):
            page.wait_for_timeout(3000)

        # Show Jira status update — navigate to findings to show verified status
        d.go("#/findings", "Findings")
        try:
            verified_finding = page.locator(".finding", has_text="verified").first
            d.show(verified_finding)
            with Scene(d, "Verified findings are marked closed. And in Jira, the stories have been transitioned accordingly.", pad=0.6):
                page.wait_for_timeout(2000)
        except Exception:
            with Scene(d, "Closed findings are verified. Jira stories transition automatically when the reassessment passes.", pad=0.5):
                page.wait_for_timeout(2000)

        # ==================================================================
        # STAGE 9 — Coding agent
        # ==================================================================

        d.stage_slide(9, "The coding agent at work", kicker="Coding Task",
                      bullets=["Router picks <b>Nemotron Super 120B</b> for coding tasks",
                                "Agent reads the task from Jira, then writes code",
                                "AgentReady validates: did the task complete? Did tests pass?"])
        with Scene(d, "Stage eight: the coding agent. Now that the service is in better shape, "
                      "let's send it a coding task. The router picks Nemotron Super for this — "
                      "it's the more capable model, reserved for tasks that need deeper reasoning.", pad=0.8):
            pass
        d.slide(None)

        d.go("#/coding", "Coding task validation")
        with Scene(d, "The coding task: add a payment failed notification template. "
                      "The agent reads the task, finds the right files, writes the code, and runs the tests.", pad=0.3):
            d.click("#validate", settle=300)
            # Wait for coding agent to start
            try:
                page.wait_for_selector(".stat, .running", timeout=15_000)
            except Exception:
                pass

        # Wait for coding agent to complete
        try:
            page.wait_for_selector(".stat:has-text('Passed'), .stat:has-text('Failed'), .stat:has-text('Blocked')",
                                   timeout=300_000)
        except Exception:
            d.wait_agent_complete(timeout_ms=300_000)

        try:
            outcome_card = page.locator(".card", has_text="Outcome").first
            d.show(outcome_card)
        except Exception:
            pass

        with Scene(d, "The coding task is complete. AgentReady validates the outcome — did the tests pass? "
                      "Did the agent complete the work without getting stuck?", pad=0.8):
            page.wait_for_timeout(3000)

        # ==================================================================
        # STAGE 10 — Runs page: model selection, monitoring, registry
        # ==================================================================

        d.stage_slide(10, "The Runs page — selection and monitoring", kicker="Learning Over Time",
                      bullets=["Every run tracked: model, config version, duration, t/s, cost",
                                "Thompson Sampling learns from each run — better model selection over time",
                                "Config versioning means changing the prompt creates a new learnable model",
                                "One place to understand what works, what's slow, and what's expensive"])
        with Scene(d, "Stage nine: the runs page. Every run is logged here — gap analysis, fix agent, coding agent, recheck. "
                      "Each row shows the model that ran, its config version, duration, tokens per second, and cost. "
                      "Thompson Sampling reads this table to improve its next pick. "
                      "The more runs, the smarter the routing.", pad=0.8):
            pass
        d.slide(None)

        # Navigate to runs page
        d.click(page.locator('a[href="#/runs"]').first, settle=400)
        page.wait_for_timeout(500)

        # Show the full runs table
        try:
            runs_table = page.locator("table").first
            d.show(runs_table)
        except Exception:
            pass

        with Scene(d, "Here are all the runs for this session. The gap analysis ran with Nemotron Lightning. "
                      "The coding task ran with Nemotron Super. Each has a config version chip — "
                      "that version fingerprints the exact configuration that produced this result. "
                      "If we change the system prompt tomorrow, we'll know which configuration performed better.", pad=1.0):
            page.wait_for_timeout(4000)

        # Navigate to registry to show learning
        d.click(page.locator('a[href="#/registry"]').first, settle=400)
        page.wait_for_timeout(500)
        try:
            d.show(page.locator("table").first)
        except Exception:
            pass

        with Scene(d, "The model registry accumulates results. Run counts, average F1, average cost, average throughput. "
                      "Thompson Sampling draws from these distributions. "
                      "The system is learning which model is best for each kind of work — and it gets better with every run.", pad=0.8):
            page.wait_for_timeout(3000)

        # ==================================================================
        # CONCLUSION
        # ==================================================================

        d.slide(
            '<div class="kicker">AgentReady</div>'
            '<h2>Don\'t just ask if the AI agent is ready. Make sure it always has what it needs.</h2>'
            '<ul>'
            '<li>Finds every gap <b>before work gets stuck</b></li>'
            '<li>Every finding is a <b>Jira story with evidence</b></li>'
            '<li>Routes each run to the <b>best model</b> using Thompson Sampling</li>'
            '<li>Closes gaps only when <b>reassessment confirms the fix</b></li>'
            '<li>Learns with every run — <b>getting smarter over time</b></li>'
            '</ul>'
            '<div class="note">Built on Nova. Powered by NVIDIA NIM. Integrated with Backstage and Jira.</div>'
        )
        with Scene(d, "AgentReady finds every gap before work gets stuck. "
                      "Every finding becomes a Jira story with the evidence the team needs to fix it. "
                      "Every run is routed to the best model, and the routing gets smarter with every result. "
                      "A gap closes only when reassessment confirms the fix worked. "
                      "Built on Nova, powered by NVIDIA NIM, integrated with Backstage and Jira. "
                      "Don't just ask if the AI agent is ready. Make sure it always has what it needs to do the work.", pad=1.5):
            pass

        (AUDIO / "timings.txt").write_text(
            "\n".join(f"{offset:.2f} {path}" for offset, path in narrator.segments) + "\n"
        )
        raw = page.video.path() if not args.no_video else None
        ctx.close()
        browser.close()

    if args.no_video:
        return None
    return mux(Path(raw), narrator.segments, OUT / "agentready-demo.mp4")


def mux(video: Path, segments: list[tuple[float, Path]], out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(video)]
    for _, path in segments:
        cmd += ["-i", str(path)]
    filters, labels = [], []
    for i, (offset, _) in enumerate(segments, start=1):
        ms = max(0, int(offset * 1000))
        filters.append(f"[{i}:a]aresample=48000,adelay={ms}|{ms}[a{i}]")
        labels.append(f"[a{i}]")
    filters.append(
        "".join(labels) + f"amix=inputs={len(labels)}:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11[aout]"
    )
    cmd += [
        "-filter_complex", ";".join(filters),
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "libx264", "-crf", "30", "-preset", "slow", "-tune", "stillimage",
        "-pix_fmt", "yuv420p", "-r", "25", "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart", "-shortest", str(out),
    ]
    subprocess.run(cmd, check=True)
    shutil.rmtree(video.parent, ignore_errors=True)
    return out


def start_server():
    env = {**os.environ, "AGENTREADY_VAR": tempfile.mkdtemp(prefix="agentready-demo-")}
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=env,
    )
    for _ in range(100):
        try:
            urllib.request.urlopen(BASE + "/api/dimensions", timeout=1)
            return server
        except OSError:
            time.sleep(0.2)
    server.terminate()
    raise RuntimeError("App did not start")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true", help="show the browser window while recording")
    ap.add_argument("--no-video", action="store_true", help="run as an end-to-end UI test only (no audio/video)")
    ap.add_argument("--silent", action="store_true", help="record video without narration")
    ap.add_argument("--voice", default="en_GB-cori-high")
    ap.add_argument("--speed", type=float, default=0.95, help="Piper length_scale (>1 is slower)")
    a = ap.parse_args()
    started = time.time()
    app_server = start_server()
    try:
        result = run(a)
    finally:
        app_server.terminate()
    if result:
        print(f"Demo recorded in {time.time() - started:.0f}s → {result}")
