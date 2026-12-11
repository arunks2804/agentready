# AgentReady

Checks whether a service is ready for AI coding agents **before** work is assigned to them. It finds missing prerequisites, assigns each gap to the owning team, and proves a fix through reassessment.

**This is a local prototype.** Real mode is the default: the Gap Analysis and Fix agents call real models. The Coding Agent runs but is not reliable yet. Simulation mode (prepared agent data) is under **Settings**.

[![AgentReady product walkthrough, click to play](docs/demo/agentready-v4-poster.jpg)](https://arunks2804.github.io/agentready/)

**▶ [Watch the product walkthrough (4:02, 1080p, with sound)](https://arunks2804.github.io/agentready/)** · [MP4 in the repo](docs/demo/agentready-v4.mp4). It follows the Nova Payments Service through one click of **Scan & Fix**: 20 script checks, 21 semantic checks, a human reviewing and editing findings, and the model registry. Every screen comes from the running app. The voiceover is AI-generated (Piper, run locally).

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

The Settings page shows which keys are present and lets you switch provider.

### Models, versions and the router

- **A model is a model family plus a version.** The model family is one LLM, such as Nemotron Super 120B. The version is a hash of the agent's run settings, shown as v1, v2 in the **Registry**: today the system prompt (fix and coding agents), the reply and context budgets, and the default provider chosen in Settings. Change one and the next run is a new version. Not yet covered: the LangGraph gap agent's own check prompts, and the provider that actually serves the model.
- **Each version keeps its own track record:** precision, recall, F1, hallucination rate, cost and latency, per agent type.
- **A Thompson-sampling router picks a model version** for the gap, fix and coding agents: quality first (F1-weighted), then cost and speed, while still exploring. The agent then runs with that version's exact configuration, which is stored with its registry row so earlier versions can be picked again.
- Code: `route_version` in `app/llm.py`, and `app/model_config.py`. Tests: `tests/test_model_versions.py`.

## How a service is assessed

AgentReady reads the service's code repository: a GitHub URL (cloned) or a local folder.

- **20 script checks across 9 areas** (`app/checks.py`): is the file, section, keyword or code pattern there? For example a CODEOWNERS file, a "Setup" heading, "acceptance criteria" in the issue template, or `print(` instead of logging. They are fast and need no model, but they don't judge whether the content is any good.
- **21 semantic checks** by the Gap Analysis Agent, a LangGraph graph (`app/gap_graph.py`). An LLM reads the content itself. 17 quality checks ask whether each item is good enough for a coding agent. 4 go deeper: API drift, downstream dependencies, observability, and subtle secrets. Each node passes what it learned to the next.
- **Backstage:** Backstage lists a service from the `catalog-info.yaml` in its repo. AgentReady checks that same file has a name, an owner and a meaningful description. It does not call the Backstage API.

## The process

1. Scripts and the Gap Analysis Agent find the gaps.
2. AgentReady records each gap and assigns it to the owning team, inside the app.
3. The Fix Agent proposes a targeted fix to the docs or code.
4. Reassessment confirms the fix.
5. The Coding Agent tries the task.

The eval runner measures recall and precision of the Gap Analysis Agent against a ground-truth set of planted gaps, so model quality is tracked over time.

## What is real and what is simulated

| Part | Simulation mode | Real mode (default) |
|---|---|---|
| 20 script checks | Real | Real |
| Prepared fixes | Real file changes | Same |
| Gap Analysis Agent | **Simulated** | Real — Groq/NVIDIA/Bedrock/Ollama |
| Fix Agent | **Simulated** | Real — proposes and writes fixes |
| Reassessment | **Simulated** | Real |
| Coding Agent | **Simulated** | Real — **not reliable** |
| Eval (recall/precision) | Real against ground truth | Real |
| Jira | Partial — read-only | Partial — read-only |

Switch modes under **Settings**.

## Nova sample services

Real-mode eval runs against four fictional Nova microservices (a payment gateway like Razorpay/Paystack, using Stripe underneath):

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
