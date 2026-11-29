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

def _keychain_api_key(provider: str) -> str:
    entry = _KEYCHAIN_SERVICES.get(provider)
    if not entry:
        return ""
    service, account = entry
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-a", account, "-s", service, "-w"],
            capture_output=True, text=True, timeout=5,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:
        return ""

# ── Rate limiter ──────────────────────────────────────────────────────────────
# Sliding 60-second window per provider. Stays 2 req below the published limit.
RATE_LIMITS: dict[str, int] = {
    "nvidia": 38,   # 40 RPM free tier
    "groq": 28,     # 30 RPM free tier
}
_rate_lock = threading.Lock()
_request_times: dict[str, deque] = {}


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
    "anthropic.claude-haiku-4-5":               {"reasoning": 2, "coding": 3, "speed": 3},
    "anthropic.claude-3-5-haiku-20241022":      {"reasoning": 3, "coding": 3, "speed": 2},
    "amazon.nova-lite-v1:0":                    {"reasoning": 1, "coding": 1, "speed": 3},
}


def route_model(settings: dict, task: str) -> str:
    """Pick the best allowed model for a task ('gap' or 'coding').

    'allowed_models' is the pool the user has enabled. Empty means use all
    provider models. The router scores each candidate and picks the highest.
    """
    provider = settings.get("provider", "ollama")
    pool = settings.get("allowed_models") or [
        m["name"] for m in PROVIDERS.get(provider, {}).get("models", [])
    ]
    if not pool:
        return ""
    dim = "reasoning" if task == "gap" else "coding"
    return max(pool, key=lambda m: (
        MODEL_PROFILE.get(m, {}).get(dim, 1),
        MODEL_PROFILE.get(m, {}).get("speed", 1) * 0.1,
    ))

PROVIDERS: dict[str, dict] = {
    "nvidia": {
        "label": "NVIDIA NIM (free tier)",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "needs_key": True,
        "models": [
            {"name": "nvidia/nemotron-3.5-lightning-30b-a3b", "label": "Nemotron Lightning 30B — fast, free", "usable": True},
            {"name": "nvidia/nemotron-3.5-super-vl-120b-a12b", "label": "Nemotron Super 120B — capable, free", "usable": True},
            {"name": "mistralai/mistral-large-4-1t-a52b", "label": "Mistral Large 4 — reasoning, free", "usable": True},
        ],
    },
    "groq": {
        "label": "Groq (free tier)",
        "base_url": "https://api.groq.com/openai/v1",
        "needs_key": True,
        "models": [
            {"name": "llama-3.3-70b-versatile", "label": "Llama 3.3 70B — versatile, free", "usable": True},
            {"name": "llama-3.1-8b-instant", "label": "Llama 3.1 8B — fast, free", "usable": True},
        ],
    },
    "bedrock": {
        "label": "AWS Bedrock",
        "base_url": "",
        "needs_key": False,
        "models": [
            {"name": "anthropic.claude-haiku-4-5", "label": "Claude Haiku 4.5 — fast", "usable": True},
            {"name": "anthropic.claude-3-5-haiku-20241022", "label": "Claude 3.5 Haiku — balanced", "usable": True},
            {"name": "amazon.nova-lite-v1:0", "label": "Amazon Nova Lite — cheapest", "usable": True},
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


def chat(settings: dict, model: str, messages: list, tools: list, schema=None) -> dict:
    provider = settings.get("provider", "ollama")
    if provider == "ollama":
        from . import ollama
        return ollama.chat(settings, model, messages, tools, schema)
    if provider in ("nvidia", "groq"):
        return _openai_chat(settings, model, messages, tools, schema)
    if provider == "bedrock":
        return _bedrock_chat(settings, model, messages, tools)
    raise LLMError(f"Unknown provider: {provider}")


def provider_status(settings: dict) -> dict:
    provider = settings.get("provider", "ollama")
    info = PROVIDERS.get(provider, PROVIDERS["ollama"])
    if provider == "ollama":
        from . import ollama
        try:
            models = ollama.installed_models(settings.get("base_url", "http://localhost:11434"))
            return {"connected": True, "error": None, "models": models}
        except ollama.OllamaError as e:
            return {"connected": False, "error": str(e), "models": []}
    keychain_key = _keychain_api_key(provider)
    has_key = bool(keychain_key) or bool(settings.get("api_key")) or not info["needs_key"]
    return {
        "connected": has_key,
        "error": None if has_key else f"No API key set for {info['label']}.",
        "models": info["models"],
        "keychain_keys": {p: bool(_keychain_api_key(p)) for p in ("nvidia", "groq")},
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
                out.append({"role": "assistant", "content": msg.get("content") or ""})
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
    return {
        "message": {"role": "assistant", "content": msg.get("content") or "", "tool_calls": tool_calls},
        "usage": {
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
        },
    }


def _openai_chat(settings: dict, model: str, messages: list, tools: list, schema=None) -> dict:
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
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if schema:
        body["response_format"] = {"type": "json_object"}

    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "AgentReady/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return _from_openai(json.loads(r.read()))
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:400]
        if e.code == 402 and provider == "nvidia":
            raise LLMError(
                "NVIDIA free credits exhausted. Add a payment method at build.nvidia.com "
                "to continue, or switch to Groq or Bedrock in Settings."
            ) from e
        if e.code == 429 and provider == "groq" and "day" in detail.lower():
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
