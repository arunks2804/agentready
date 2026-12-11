"""Model versions: what a "model" is in AgentReady.

A model is an LLM (the model family shown in the registry, e.g. Nemotron Super
120B) plus one complete configuration: system prompt, inference parameters and
provider.  The configuration's hash is the model's version (v1, v2, ...).

The router picks a model *version*, and the agent then runs with exactly that
version's configuration, so a version's track record always describes the
configuration that produced it.
"""
import hashlib
import json

TEMPERATURE = 0.1             # hardcoded in llm.py
ANALYSIS_REPLY_TOKENS = 5000


def _prompt_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def default_prompt(kind: str) -> str:
    """The system prompt the code currently ships for this agent type."""
    from .agents import GAP_SYSTEM, CODING_SYSTEM
    from .fix_agent import FIX_SYSTEM
    return {"gap": GAP_SYSTEM, "recheck": GAP_SYSTEM, "fix": FIX_SYSTEM,
            "coding": CODING_SYSTEM}.get(kind, "")


def settings_for(settings: dict, kind: str, model: str) -> dict:
    """Per-model inference settings (thinking models get more reply tokens)."""
    if model not in settings.get("thinking_models", []):
        return {**settings, "think": None}
    if kind == "coding":
        return {**settings, "think": False}
    return {**settings, "think": True,
            "num_predict": max(settings.get("num_predict", 1500), ANALYSIS_REPLY_TOKENS)}


def build_config(kind: str, settings: dict) -> dict:
    """The full configuration these settings would run with."""
    return {
        "system_prompt": settings.get("system_prompt") or default_prompt(kind),
        "temperature": TEMPERATURE,
        "num_predict": settings.get("num_predict", 1500),
        "num_ctx": settings.get("num_ctx", 12288),
        "think": settings.get("think"),
        "provider": settings.get("provider", "ollama"),
    }


def config_hash(config: dict) -> str:
    """The version id.  Same formula as before versions were stored, so
    registry rows recorded earlier keep their hash."""
    blob = json.dumps({
        "prompt_hash": _prompt_hash(config["system_prompt"]) if config.get("system_prompt") else "unknown",
        "temperature": config.get("temperature", TEMPERATURE),
        "num_predict": config.get("num_predict", 1500),
        "num_ctx": config.get("num_ctx", 12288),
        "think": config.get("think"),
        "provider": config.get("provider", "ollama"),
    }, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


def current_version(kind: str, settings: dict, model: str) -> dict:
    """The version this model would run as with today's code and settings."""
    config = build_config(kind, settings_for(settings, kind, model))
    return {"model": model, "config_hash": config_hash(config), "config": config}


def apply_version(settings: dict, kind: str, version: dict | None, model: str) -> dict:
    """Settings for one run of `model`, using the chosen version's config when
    the router picked that model; otherwise the model's current config."""
    if not version or version.get("model") != model or not version.get("config"):
        return settings_for(settings, kind, model)
    cfg = version["config"]
    return {**settings,
            "system_prompt": cfg.get("system_prompt"),
            "num_predict": cfg.get("num_predict", settings.get("num_predict", 1500)),
            "num_ctx": cfg.get("num_ctx", settings.get("num_ctx", 12288)),
            "think": cfg.get("think"),
            "provider": cfg.get("provider", settings.get("provider", "ollama"))}
