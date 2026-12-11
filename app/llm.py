"""Multi-provider LLM client.

Normalises NVIDIA NIM, Groq, AWS Bedrock, and Ollama to the Ollama wire shape
so agents.py needs no changes.
"""
import json
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from typing import Any

# ── Keychain ──────────────────────────────────────────────────────────────────
_KEYCHAIN_SERVICES = {
    "nvidia": ("agentready-nvidia", "nvidia"),
    "groq":   ("agentready-groq",   "groq"),
}

_ENV_KEYS = {
    "nvidia": "NVIDIA_API_KEY",
    "groq":   "GROQ_API_KEY",
}

def _keychain_api_key(provider: str) -> str:
    import os
    entry = _KEYCHAIN_SERVICES.get(provider)
    if entry:
        service, account = entry
        try:
            result = subprocess.run(
                ["security", "find-generic-password", "-a", account, "-s", service, "-w"],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
        except Exception:
            pass
    # Fallback: env var (set by /api/keys on non-macOS or as override)
    return os.environ.get(_ENV_KEYS.get(provider, ""), "")

# ── Rate limiter ──────────────────────────────────────────────────────────────
# Sliding 60-second window per provider. Stays 2 req below the published limit.
RATE_LIMITS: dict[str, int] = {
    "nvidia": 38,   # 40 RPM free tier
    "groq": 28,     # 30 RPM free tier
}
_rate_lock = threading.Lock()
_request_times: dict[str, deque] = {}

# Daily quota exhaustion tracking — reset at midnight UTC.
# When a provider returns a daily-limit 429, it is added here and excluded
# from routing until the next UTC day.
_daily_exhausted: set[str] = set()
_exhausted_day: int = -1  # UTC day number when _daily_exhausted was last reset


def _daily_exhausted_reset():
    """Reset the exhausted set at the start of a new UTC day."""
    global _exhausted_day
    today = time.gmtime().tm_yday
    if today != _exhausted_day:
        _daily_exhausted.clear()
        _exhausted_day = today


def mark_daily_exhausted(provider: str):
    """Mark a provider as having hit its daily quota."""
    _daily_exhausted_reset()
    _daily_exhausted.add(provider)


def is_daily_exhausted(provider: str) -> bool:
    _daily_exhausted_reset()
    return provider in _daily_exhausted


def _rate_limit(provider: str) -> None:
    limit = RATE_LIMITS.get(provider)
    if not limit:
        return
    with _rate_lock:
        now = time.monotonic()
        times = _request_times.setdefault(provider, deque())
        cutoff = now - 60.0
        while times and times[0] < cutoff:
            times.popleft()
        if len(times) >= limit:
            wait = 60.0 - (now - times[0]) + 0.1
            time.sleep(max(0.0, wait))
            now = time.monotonic()
            cutoff = now - 60.0
            while times and times[0] < cutoff:
                times.popleft()
        times.append(time.monotonic())


# ── Simulated cost table ($/1M tokens, using published paid-tier rates) ───────
# Used to give a dollar-equivalent cost estimate even on free-tier runs.
MODEL_PRICE: dict[str, dict] = {
    "nvidia/nemotron-3.5-lightning-30b-a3b":    {"input": 0.20,  "output": 0.20},
    "nvidia/nemotron-3.5-super-vl-120b-a12b":   {"input": 1.00,  "output": 1.00},
    "mistralai/mistral-large-4-1t-a52b":        {"input": 2.00,  "output": 6.00},
    "llama-3.3-70b-versatile":                  {"input": 0.59,  "output": 0.79},
    "llama-3.1-8b-instant":                     {"input": 0.05,  "output": 0.08},
    "openai/gpt-oss-120b":                      {"input": 0.90,  "output": 1.80},
    "openai/gpt-oss-20b":                       {"input": 0.20,  "output": 0.40},
    "qwen/qwen3.8-27b":                         {"input": 0.40,  "output": 0.80},
    "anthropic.claude-haiku-4-5":               {"input": 0.80,  "output": 4.00},
    "anthropic.claude-3-5-haiku-20241022":      {"input": 0.80,  "output": 4.00},
    "amazon.nova-lite-v1:0":                    {"input": 0.06,  "output": 0.24},
}


def simulated_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    prices = MODEL_PRICE.get(model, {"input": 0.50, "output": 1.50})
    return round((prompt_tokens * prices["input"] + completion_tokens * prices["output"]) / 1_000_000, 8)


# ── Model router ──────────────────────────────────────────────────────────────
# reasoning = best for gap analysis (reading docs, spotting inconsistencies)
# coding    = best for writing / changing code
# speed     = fastest (prefer when both are equal)
MODEL_PROFILE: dict[str, dict] = {
    "nvidia/nemotron-3.5-lightning-30b-a3b":    {"reasoning": 2, "coding": 2, "speed": 3},
    "nvidia/nemotron-3.5-super-vl-120b-a12b":   {"reasoning": 3, "coding": 3, "speed": 1},
    "mistralai/mistral-large-4-1t-a52b":        {"reasoning": 3, "coding": 3, "speed": 2},
    "llama-3.3-70b-versatile":                  {"reasoning": 3, "coding": 3, "speed": 2},
    "llama-3.1-8b-instant":                     {"reasoning": 1, "coding": 2, "speed": 3},
    "openai/gpt-oss-120b":                      {"reasoning": 2, "coding": 3, "speed": 2},
    "openai/gpt-oss-20b":                       {"reasoning": 1, "coding": 2, "speed": 3},
    "qwen/qwen3.8-27b":                         {"reasoning": 3, "coding": 3, "speed": 3},
    "anthropic.claude-haiku-4-5":               {"reasoning": 2, "coding": 3, "speed": 3},
    "anthropic.claude-3-5-haiku-20241022":      {"reasoning": 3, "coding": 3, "speed": 2},
    "amazon.nova-lite-v1:0":                    {"reasoning": 1, "coding": 1, "speed": 3},
}


def route_model(settings: dict, task: str) -> str:
    """Name of the LLM in the model version the router picks (see route_version)."""
    version = route_version(settings, task)
    return version["model"] if version else ""


def _model_pool(settings: dict) -> list[str]:
    allowed = settings.get("allowed_models") or []
    if allowed:
        return list(allowed)
    pool = []
    for pname, pinfo in PROVIDERS.items():
        if pname == "ollama":
            continue
        if pname == "bedrock":
            try:
                import boto3  # noqa: F401
            except ImportError:
                continue
        has_key = bool(_keychain_api_key(pname)) if pinfo["needs_key"] else True
        if has_key and not is_daily_exhausted(pname):
            pool.extend(m["name"] for m in pinfo["models"] if m.get("usable", True))
    if not pool:
        provider = settings.get("provider", "ollama")
        pool = [m["name"] for m in PROVIDERS.get(provider, {}).get("models", [])]
    return pool


def version_candidates(settings: dict, task: str) -> list[dict]:
    """Every model version the router may pick for this agent type.

    A model version is an LLM plus one full configuration (system prompt,
    inference parameters, provider); its config hash is the registry version
    (v1, v2, ...).  Candidates are, for each LLM in the pool:
      * the version it would run as with today's code and settings, scored on
        that version's registry row if it has one, else unseen; and
      * every earlier version in the registry whose configuration was stored,
        so it can be run again exactly.
    Each candidate is {"model", "config_hash", "config", "stats"}.
    """
    from . import model_config
    pool = _model_pool(settings)
    rows: dict[tuple[str, str], dict] = {}
    try:
        from . import store as _store
        for row in _store.list_model_registry():
            if row["agent_type"] == task and row["model"] in pool:
                rows[(row["model"], row["prompt_hash"])] = dict(row)
    except Exception:
        pass  # registry unavailable: every version is scored as unseen

    candidates = []
    for model in pool:
        current = model_config.current_version(task, settings, model)
        candidates.append({**current, "stats": rows.get((model, current["config_hash"]))})
        for (row_model, row_hash), row in rows.items():
            if row_model != model or row_hash == current["config_hash"]:
                continue
            try:
                config = json.loads(row.get("config_json") or "")
            except (TypeError, ValueError):
                continue  # recorded before configs were stored: cannot be re-run exactly
            candidates.append({"model": model, "config_hash": row_hash, "config": config, "stats": row})
    return candidates


def route_version(settings: dict, task: str) -> dict | None:
    """Pick the model version (LLM + configuration) for a task by Thompson Sampling.

    Each version keeps a Beta distribution over its quality from its own
    registry row.  On every call we draw one sample per version and pick the
    highest score.  Unseen versions start at Beta(1,1) (flat: anything is
    possible), so they get tried early and then compete on their own record.
    Established versions with high quality win most of the time but not
    always, which avoids lock-in and lets the router notice a version degrading.

    Falls back to static MODEL_PROFILE greedy selection of each LLM's current
    version while no version has a track record.
    """
    import random

    candidates = version_candidates(settings, task)
    if not candidates:
        return None

    if any(c["stats"] for c in candidates):
        # Multi-objective Thompson Sampling:
        #   score = quality_sample * cost_factor^COST_W * speed_factor^LATENCY_W
        #
        # quality_sample: Beta(successes+1, failures+1) draw, successes F1-weighted.
        # cost_factor:    min_cost_in_pool / version_cost; cheapest gets 1.0.
        #   Source: registry avg_cost_usd (measured), MODEL_PRICE proxy otherwise.
        # speed_factor:   version_tps / max_tps; fastest gets 1.0.
        #   Source: registry avg_throughput_tps (measured), MODEL_PROFILE otherwise.
        # Exponents keep quality dominant while still routing away from versions
        # that are consistently slow or expensive once they have a track record.
        COST_W    = 0.30
        LATENCY_W = 0.20
        _PROXY_TOKENS = (1500, 500)  # (input, output) token proxy for cost fallback

        def _quality_sample(c: dict) -> float:
            row = c["stats"]
            if row:
                run_count = row["run_count"] or 0
                avg_f1 = row.get("avg_f1")
                if avg_f1 is not None and run_count > 0:
                    effective_successes = avg_f1 * run_count
                    effective_failures  = run_count - effective_successes
                else:
                    effective_successes = max(0, run_count - (row["failure_count"] or 0))
                    effective_failures  = row["failure_count"] or 0
            else:
                effective_successes = 0
                effective_failures  = 0
            return random.betavariate(effective_successes + 1, effective_failures + 1)

        def _cost_estimate(c: dict) -> float:
            row = c["stats"]
            if row and row.get("avg_cost_usd") is not None:
                return max(row["avg_cost_usd"], 1e-9)
            prices = MODEL_PRICE.get(c["model"], {"input": 0.50, "output": 1.50})
            inp, out = _PROXY_TOKENS
            return max((inp * prices["input"] + out * prices["output"]) / 1_000_000, 1e-9)

        def _throughput_estimate(c: dict) -> float:
            # Tokens/second separates hardware speed from output verbosity.
            # Fall back to MODEL_PROFILE speed (3→~75 t/s, 2→~50, 1→~25).
            row = c["stats"]
            if row and row.get("avg_throughput_tps") is not None:
                return max(row["avg_throughput_tps"], 0.1)
            return MODEL_PROFILE.get(c["model"], {}).get("speed", 2) * 25.0

        costs = [_cost_estimate(c) for c in candidates]
        tps   = [_throughput_estimate(c) for c in candidates]
        min_cost, max_tps = min(costs), max(tps)
        scores = [_quality_sample(c) * (min_cost / costs[i]) ** COST_W * (tps[i] / max_tps) ** LATENCY_W
                  for i, c in enumerate(candidates)]
        best = candidates[max(range(len(candidates)), key=scores.__getitem__)]
    else:
        # Fallback: static greedy over each LLM's current version (first ever run)
        dim = "reasoning" if task == "gap" else "coding"
        best = max(candidates, key=lambda c: (
            MODEL_PROFILE.get(c["model"], {}).get(dim, 1),
            MODEL_PROFILE.get(c["model"], {}).get("speed", 1) * 0.1,
        ))
    return {k: best[k] for k in ("model", "config_hash", "config")}

PROVIDERS: dict[str, dict] = {
    "nvidia": {
        "label": "NVIDIA NIM (free tier)",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "needs_key": True,
        "models": [
            {"name": "nvidia/nemotron-3.5-lightning-30b-a3b", "label": "Nemotron Lightning 30B — fast, free", "usable": True},
            {"name": "nvidia/nemotron-3.5-super-vl-120b-a12b", "label": "Nemotron Super 120B — capable, free", "usable": True},
            {"name": "mistralai/mistral-large-4-1t-a52b", "label": "Mistral Large 4 — times out on NVIDIA", "usable": False},
        ],
    },
    "groq": {
        "label": "Groq (free tier)",
        "base_url": "https://api.groq.com/openai/v1",
        "needs_key": True,
        "models": [
            {"name": "openai/gpt-oss-120b", "label": "GPT OSS 120B — Groq truncates large tool calls", "usable": False},
            {"name": "openai/gpt-oss-20b", "label": "GPT OSS 20B — fast, free", "usable": True},
            {"name": "qwen/qwen3.8-27b", "label": "Qwen 3.8 27B — non-standard tool calls", "usable": False},
            {"name": "llama-3.3-70b-versatile", "label": "Llama 3.3 70B — not available on Groq", "usable": False},
        ],
    },
    "bedrock": {
        "label": "AWS Bedrock",
        "base_url": "",
        "needs_key": False,
        "models": [
            {"name": "anthropic.claude-haiku-4-5", "label": "Claude Haiku 4.5 — fast", "usable": False},
            {"name": "anthropic.claude-3-5-haiku-20241022", "label": "Claude 3.5 Haiku — balanced", "usable": False},
            {"name": "amazon.nova-lite-v1:0", "label": "Amazon Nova Lite — cheapest", "usable": False},
        ],
    },
    "ollama": {
        "label": "Ollama (local)",
        "base_url": "http://localhost:11434",
        "needs_key": False,
        "models": [],
    },
}


class LLMError(RuntimeError):
    pass


def _provider_for_model(model: str) -> str:
    """Return the provider name that owns this model, or '' if unknown."""
    for pname, pinfo in PROVIDERS.items():
        if any(m["name"] == model for m in pinfo["models"]):
            return pname
    return ""


def _daily_fallback(exhausted_provider: str, settings: dict, messages: list,
                    tools: list, schema) -> dict | None:
    """Try the same call on a different provider when daily limit is hit.

    Picks the best available model from any non-exhausted provider that has
    an API key configured and returns its response, or None if no fallback exists.
    """
    for pname, pinfo in PROVIDERS.items():
        if pname in ("ollama", "bedrock", exhausted_provider):
            continue
        if is_daily_exhausted(pname):
            continue
        has_key = bool(_keychain_api_key(pname)) if pinfo["needs_key"] else True
        if not has_key:
            continue
        candidates = [m["name"] for m in pinfo["models"] if m.get("usable", True)]
        if not candidates:
            continue
        fallback_model = candidates[0]
        try:
            return _openai_chat(settings, fallback_model, messages, tools, schema, provider=pname)
        except LLMError:
            mark_daily_exhausted(pname)
    return None


def chat(settings: dict, model: str, messages: list, tools: list, schema=None) -> dict:
    # Derive provider from the model name so cross-provider routing works.
    provider = _provider_for_model(model) or settings.get("provider", "ollama")
    if provider == "ollama":
        from . import ollama
        return ollama.chat(settings, model, messages, tools, schema)
    if provider in ("nvidia", "groq"):
        return _openai_chat(settings, model, messages, tools, schema, provider=provider)
    if provider == "bedrock":
        return _bedrock_chat(settings, model, messages, tools)
    raise LLMError(f"Unknown provider: {provider}")


def provider_status(settings: dict) -> dict:
    provider = settings.get("provider", "ollama")
    info = PROVIDERS.get(provider, PROVIDERS["ollama"])
    keychain_keys = {p: bool(_keychain_api_key(p)) for p in ("nvidia", "groq")}

    # All models available across every configured provider (for cross-provider routing display)
    _has_boto3 = True
    try:
        import boto3  # noqa: F401
    except ImportError:
        _has_boto3 = False
    all_available_models: list[dict] = []
    for pname, pinfo in PROVIDERS.items():
        if pname == "ollama":
            continue
        if pname == "bedrock" and not _has_boto3:
            continue
        has = keychain_keys.get(pname, False) if pinfo["needs_key"] else True
        if has:
            for m in pinfo["models"]:
                if m.get("usable", True):
                    all_available_models.append({**m, "provider": pname})

    from . import langsmith_tracer
    if provider == "ollama":
        from . import ollama
        try:
            models = ollama.installed_models(settings.get("base_url", "http://localhost:11434"))
            return {"connected": True, "error": None, "models": models,
                    "keychain_keys": keychain_keys, "langsmith_key": langsmith_tracer.has_key(),
                    "all_available_models": all_available_models}
        except ollama.OllamaError as e:
            return {"connected": False, "error": str(e), "models": [],
                    "keychain_keys": keychain_keys, "langsmith_key": langsmith_tracer.has_key(),
                    "all_available_models": all_available_models}
    keychain_key = _keychain_api_key(provider)
    has_key = bool(keychain_key) or bool(settings.get("api_key")) or not info["needs_key"]
    return {
        "connected": has_key,
        "error": None if has_key else f"No API key set for {info['label']}.",
        "models": info["models"],
        "all_available_models": all_available_models,
        "keychain_keys": keychain_keys,
        "langsmith_key": langsmith_tracer.has_key(),
    }


# ── OpenAI-compatible (NVIDIA NIM, Groq) ─────────────────────────────────────

def _to_openai_messages(messages: list) -> list:
    out: list[dict] = []
    pending: list[tuple[str, str]] = []  # (call_id, tool_name) awaiting results

    for msg in messages:
        role = msg["role"]
        if role in ("system", "user"):
            out.append({"role": role, "content": msg.get("content") or ""})
        elif role == "assistant":
            tool_calls = msg.get("tool_calls") or []
            if tool_calls:
                pending = []
                oa_calls = []
                for i, tc in enumerate(tool_calls):
                    cid = f"call_{len(out)}_{i}"
                    name = tc["function"]["name"]
                    args = tc["function"].get("arguments") or {}
                    pending.append((cid, name))
                    oa_calls.append({
                        "id": cid, "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args) if isinstance(args, dict) else (args or "{}")},
                    })
                out.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": oa_calls})
            else:
                content = msg.get("content") or ""
                if content:  # skip empty no-op assistant turns (NVIDIA rejects them)
                    out.append({"role": "assistant", "content": content})
        elif role == "tool":
            name = msg.get("tool_name", "")
            cid = None
            for i, (c, n) in enumerate(pending):
                if n == name:
                    cid = c
                    pending = pending[:i] + pending[i + 1:]
                    break
            if cid is None and pending:
                cid, _ = pending.pop(0)
            out.append({"role": "tool", "tool_call_id": cid or "call_0", "content": msg.get("content") or ""})
    return out


def _resolve_refs(schema: dict) -> dict:
    """Flatten $defs/$ref into a schema with no $ref links (required by NVIDIA and strict APIs)."""
    import copy
    schema = copy.deepcopy(schema)
    defs = schema.pop("$defs", {})

    def _resolve(obj: Any) -> Any:
        if isinstance(obj, dict):
            if "$ref" in obj:
                ref = obj["$ref"]
                if ref.startswith("#/$defs/"):
                    name = ref[len("#/$defs/"):]
                    return _resolve(copy.deepcopy(defs.get(name, {})))
            return {k: _resolve(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_resolve(item) for item in obj]
        return obj

    return _resolve(schema)


def _strip_fences(text: str) -> str:
    """Remove leading/trailing markdown code fences so JSON can be parsed directly."""
    import re as _re
    return _re.sub(r"^\s*```[a-z]*\s*|\s*```\s*$", "", text, flags=_re.DOTALL).strip()


def _from_openai(resp: dict) -> dict:
    msg = resp["choices"][0]["message"]
    tool_calls = []
    for tc in (msg.get("tool_calls") or []):
        args = tc["function"].get("arguments", "{}")
        try:
            parsed: Any = json.loads(args) if isinstance(args, str) else args
        except (json.JSONDecodeError, TypeError):
            parsed = {}
        tool_calls.append({"function": {"name": tc["function"]["name"], "arguments": parsed}})
    usage = resp.get("usage") or {}
    content = msg.get("content") or ""
    if "<think>" in content:
        import re as _re_think
        content = _re_think.sub(r"<think>.*?</think>", "", content, flags=_re_think.DOTALL).strip()
    if content.startswith("```"):
        content = _strip_fences(content)
    return {
        "message": {"role": "assistant", "content": content, "tool_calls": tool_calls},
        "usage": {
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
        },
    }


def _openai_chat(settings: dict, model: str, messages: list, tools: list, schema=None, provider: str = "") -> dict:
    if not provider:
        provider = settings.get("provider", "nvidia")
    _rate_limit(provider)
    base_url = PROVIDERS[provider]["base_url"]
    api_key = _keychain_api_key(provider) or settings.get("api_key", "")
    timeout = settings.get("timeout_s", 300)

    body: dict[str, Any] = {
        "model": model,
        "messages": _to_openai_messages(messages),
        "temperature": 0.1,
        "max_tokens": settings.get("num_predict", 1500),
    }
    schema_call = False
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    elif schema:
        # Conclude step (tools=[], schema set): force a tool call so the model returns
        # structured JSON that we can parse reliably. Works on NVIDIA, Groq, and similar
        # OpenAI-compatible providers. We convert the tool call arguments back to plain
        # JSON content for conclude() to parse.
        body["tools"] = [{"type": "function", "function": {"name": "submit_report", "parameters": _resolve_refs(schema)}}]
        body["tool_choice"] = "required"
        schema_call = True
    elif provider == "groq":
        # Groq rejects responses where the model calls a tool that wasn't declared;
        # setting tool_choice:none prevents the model from generating tool calls.
        body["tool_choice"] = "none"

    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "AgentReady/1.0",
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                resp = _from_openai(json.loads(r.read()))
                if schema_call:
                    # Convert the forced submit_report tool call back to plain JSON content.
                    tcs = resp.get("message", {}).get("tool_calls") or []
                    if tcs:
                        args = tcs[0]["function"].get("arguments", {})
                        resp["message"] = {
                            "role": "assistant",
                            "content": json.dumps(args) if isinstance(args, dict) else str(args),
                            "tool_calls": [],
                        }
                return resp
        except urllib.error.HTTPError as e:
            raw_detail = e.read().decode(errors="replace")
            detail = raw_detail[:400]
            # Groq rejects when a model's tool call doesn't match the expected format.
            # failed_generation contains the raw output — extract the tool name and args
            # from either OpenAI-JSON or XML-style (<tool_call><function=name><parameters>{...})
            # and return as a proper tool call (main loop) or as content (conclude/schema_call).
            if e.code == 400 and provider == "groq":
                try:
                    err_obj = json.loads(raw_detail, strict=False).get("error", {})
                    if err_obj.get("code") == "tool_use_failed":
                        failed_gen = err_obj.get("failed_generation", "")
                        if failed_gen:
                            import re as _re_recover
                            # Try <parameters>{JSON}</parameters> style first
                            xml_match = _re_recover.search(
                                r'<function=(\w+)>.*?<parameters>\s*(\{.*\})\s*(?:</parameters>|$)',
                                failed_gen, _re_recover.DOTALL,
                            )
                            # Try < parameter=key>value</parameter> style (Qwen/Groq)
                            kv_fn = _re_recover.search(r'<function=(\w+)>', failed_gen)
                            kv_params = _re_recover.findall(
                                r'<\s*parameter=(\w+)\s*>\s*(.*?)\s*</parameter>',
                                failed_gen, _re_recover.DOTALL,
                            )
                            if xml_match:
                                tool_name = xml_match.group(1)
                                args: Any = json.loads(xml_match.group(2))
                            elif kv_fn and kv_params:
                                tool_name = kv_fn.group(1)
                                args = {k: v.strip() for k, v in kv_params}
                            else:
                                tool_data = json.loads(failed_gen)
                                tool_name = tool_data.get("name", "")
                                args = tool_data.get("arguments", {})
                            if schema_call:
                                # Conclude step: return args as JSON content
                                content_out = json.dumps(args) if isinstance(args, dict) else str(args)
                                return {
                                    "message": {"role": "assistant", "content": content_out, "tool_calls": []},
                                    "usage": {"prompt_tokens": 0, "completion_tokens": 0},
                                }
                            elif tool_name:
                                # Main loop: return as a proper tool call
                                return {
                                    "message": {"role": "assistant", "content": "", "tool_calls": [
                                        {"function": {"name": tool_name, "arguments": args}},
                                    ]},
                                    "usage": {"prompt_tokens": 0, "completion_tokens": 0},
                                }
                except (json.JSONDecodeError, KeyError, TypeError):
                    pass
            is_itpm = e.code == 429 and ("per_minute" in detail or "per minute" in detail.lower() or "itpm" in detail.lower())
            if is_itpm and attempt < 2:
                # Input-tokens-per-minute limit: wait for the bucket to refill.
                time.sleep(62)
                continue
            if e.code == 402 and provider == "nvidia":
                mark_daily_exhausted("nvidia")
                fallback = _daily_fallback(provider, settings, messages, tools, schema)
                if fallback is not None:
                    return fallback
                raise LLMError(
                    "NVIDIA free credits exhausted. Add a payment method at build.nvidia.com "
                    "to continue, or switch to Groq or Bedrock in Settings."
                ) from e
            if e.code == 429 and provider == "groq" and "day" in detail.lower() and not is_itpm:
                mark_daily_exhausted("groq")
                # Try falling back to another provider before giving up
                fallback = _daily_fallback(provider, settings, messages, tools, schema)
                if fallback is not None:
                    return fallback
                raise LLMError(
                    "Groq daily request limit reached. Free tier resets at midnight UTC. "
                    "Upgrade at console.groq.com or switch provider in Settings."
                ) from e
            if e.code == 429:
                raise LLMError(
                    f"{provider} rate limit hit (429). AgentReady will retry automatically on the next run."
                ) from e
            raise LLMError(f"{provider} returned {e.code}: {detail}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise LLMError(f"Could not reach {provider}: {e}") from e
    raise LLMError(f"{provider} input-token-per-minute limit hit repeatedly. Try again in a few minutes.")


# ── AWS Bedrock ───────────────────────────────────────────────────────────────

def _to_bedrock_messages(messages: list) -> tuple[list, list]:
    system_parts: list[dict] = []
    out: list[dict] = []
    pending: list[tuple[str, str]] = []

    for msg in messages:
        role = msg["role"]
        if role == "system":
            system_parts.append({"text": msg.get("content") or ""})
        elif role == "user":
            out.append({"role": "user", "content": [{"text": msg.get("content") or ""}]})
            pending = []
        elif role == "assistant":
            tool_calls = msg.get("tool_calls") or []
            content: list[dict] = []
            if msg.get("content"):
                content.append({"text": msg["content"]})
            if tool_calls:
                pending = []
                for i, tc in enumerate(tool_calls):
                    tid = f"tool_{len(out)}_{i}"
                    pending.append((tid, tc["function"]["name"]))
                    content.append({"toolUse": {
                        "toolUseId": tid,
                        "name": tc["function"]["name"],
                        "input": tc["function"].get("arguments") or {},
                    }})
            out.append({"role": "assistant", "content": content or [{"text": ""}]})
        elif role == "tool":
            name = msg.get("tool_name", "")
            tid = None
            for i, (t, n) in enumerate(pending):
                if n == name:
                    tid = t
                    pending = pending[:i] + pending[i + 1:]
                    break
            if tid is None and pending:
                tid, _ = pending.pop(0)
            result_block = {"toolResult": {"toolUseId": tid or "tool_0", "content": [{"text": msg.get("content") or ""}]}}
            if out and out[-1]["role"] == "user":
                out[-1]["content"].append(result_block)
            else:
                out.append({"role": "user", "content": [result_block]})
    return system_parts, out


def _from_bedrock(resp: dict) -> dict:
    content_parts = (resp.get("output", {}).get("message") or {}).get("content") or []
    text = ""
    tool_calls = []
    for part in content_parts:
        if "text" in part:
            text += part["text"]
        elif "toolUse" in part:
            tu = part["toolUse"]
            tool_calls.append({"function": {"name": tu["name"], "arguments": tu.get("input") or {}}})
    usage = resp.get("usage") or {}
    return {
        "message": {"role": "assistant", "content": text, "tool_calls": tool_calls},
        "usage": {
            "prompt_tokens": usage.get("inputTokens", 0),
            "completion_tokens": usage.get("outputTokens", 0),
        },
    }


def _bedrock_chat(settings: dict, model: str, messages: list, tools: list) -> dict:
    _rate_limit("bedrock")
    try:
        import boto3
    except ImportError as e:
        raise LLMError("boto3 is required for Bedrock. Run: pip install boto3") from e

    region = settings.get("aws_region", "us-east-1")
    system_parts, bedrock_messages = _to_bedrock_messages(messages)

    kwargs: dict[str, Any] = {
        "modelId": model,
        "messages": bedrock_messages,
        "inferenceConfig": {"maxTokens": settings.get("num_predict", 1500), "temperature": 0.1},
    }
    if system_parts:
        kwargs["system"] = system_parts
    if tools:
        kwargs["toolConfig"] = {"tools": [
            {"toolSpec": {"name": t["function"]["name"], "description": t["function"].get("description", ""),
                          "inputSchema": {"json": t["function"].get("parameters", {"type": "object", "properties": {}})}}}
            for t in tools
        ]}
    try:
        client = boto3.client("bedrock-runtime", region_name=region)
        return _from_bedrock(client.converse(**kwargs))
    except Exception as e:
        raise LLMError(f"Bedrock error: {e}") from e
