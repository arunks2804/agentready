# AgentReady

Checks whether a service is ready for AI coding agents **before** work is assigned to them. It finds missing prerequisites, assigns each gap to the owning team, and proves a fix through reassessment.

**This is a local prototype. The demo runs in Simulation mode.** Agent steps use prepared data, because the real Coding Agent is not reliable yet. Script checks and file fixes are real.

[![AgentReady demo — click to play](docs/demo/agentready-demo-preview.gif)](https://arunks2804.github.io/agentready/)

**▶ [Watch the narrated demo (2:49, 1080p, with sound)](https://arunks2804.github.io/agentready/)** · [download the MP4](docs/demo/agentready-demo.mp4). The video was recorded on one machine. Nothing runs in your browser. The voiceover is AI-generated (Piper, run locally).

📄 [PRODUCT_BRIEF.md](PRODUCT_BRIEF.md) covers the product and its scope. 🎬 [DEMO_RUNBOOK.md](DEMO_RUNBOOK.md) gives a click-by-click script. 📊 [docs/examples/SUMMARY.md](docs/examples/SUMMARY.md) has the real model results.

## Run

```bash
python3 -m pip install -r requirements.txt
python3 -m uvicorn app.main:app --port 8010
```

Open http://127.0.0.1:8010. Tests: `python3 -m pytest`.

## LLM providers

Real mode supports **Groq** (default), **NVIDIA NIM**, **AWS Bedrock**, and **Ollama**. API keys for Groq and NVIDIA are read automatically from macOS Keychain — never stored in SQLite or `.env`.

```bash
# Store once — AgentReady reads these on every run
security add-generic-password -a "groq"   -s "agentready-groq"   -w "YOUR_GROQ_KEY"
security add-generic-password -a "nvidia" -s "agentready-nvidia" -w "YOUR_NVIDIA_KEY"
```

The Settings page shows which keys are present and lets you switch provider. The router picks the best model per task (gap vs coding) based on a weighted score of pass rate, speed, and cost.

## The process

1. Scripts and the Gap Analysis Agent find the gaps.
2. AgentReady records each gap and assigns it to the owning team, inside the app.
3. The Fix Agent proposes a targeted fix to the docs or code.
4. Reassessment confirms the fix.
5. The Coding Agent tries the task.

The eval runner measures recall and precision of the Gap Analysis Agent against a ground-truth set of planted gaps, so model quality is tracked over time.

## What is real and what is simulated

| Part | Simulation mode (default) | Real mode |
|---|---|---|
| 17 readiness checks | Real | Real |
| Prepared fixes | Real file changes | Same |
| Gap Analysis Agent | **Simulated** | Real — Groq/NVIDIA/Bedrock/Ollama |
| Fix Agent | **Simulated** | Real — proposes and writes fixes |
| Reassessment | **Simulated** | Real |
| Coding Agent | **Simulated** | Real — **not reliable** |
| Eval (recall/precision) | Real against ground truth | Real |
| Jira | Partial — read-only | Partial — read-only |

Switch modes under **Settings**.

## NovaPay sample services

Real-mode eval runs against four fictional NovaPay microservices (a payment gateway like Razorpay/Paystack, using Stripe underneath):

| Service | Owns | Planted gap |
|---|---|---|
| `payments-service` | Card payment processing, refunds | 422 response not in OpenAPI contract |
| `identity-service` | User auth, KYC | KYC status mismatch: code vs README |
| `ledger-service` | Double-entry accounting | CURRENCY_MISMATCH never raised |
| `fraud-service` | Risk scoring | FRAUD_THRESHOLD env var ignored |

Five gaps total. The eval runner measures whether the Gap Analysis Agent finds them (`GET /api/eval`).

## Safety of real runs

Model-written code runs only in a temporary copy of a bundled sample, with an allowlisted test command, under a macOS sandbox with no network, no writes outside the copy and no reads of the home folder. If the sandbox is unavailable, the run is refused. A model's claim of success is never trusted: AgentReady reads the diff and runs its own acceptance tests.

## Re-record the demo

You need ffmpeg and a Piper voice in `var/voices/`:

```bash
python3 -m pip install -r requirements-demo.txt
python3 -m playwright install chromium
python3 -m piper.download_voices --download-dir var/voices en_GB-cori-high
python3 scripts/record_demo.py
```

The recorder runs its own copy of the app on port 8019 and stops if the app does not show what the narration says.

## Limits

- This is a proof of concept, not a production system. It has no login and should stay on localhost.
- The sandbox is macOS only. Registered repositories get static checks only; their code is never run.
- A good readiness result does not guarantee every future task. Any conclusion applies only to this service, setup and scenario.
