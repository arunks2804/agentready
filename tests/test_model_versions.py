"""The router picks a model version (LLM + configuration), not just an LLM."""
import hashlib
import json
import random

from app import jobs, llm, model_config, store

LLM = "test/llm-a"
OTHER = "test/llm-b"


def _settings(**extra):
    return {**store.get_settings(), "provider": "nvidia", "allowed_models": [LLM],
            "thinking_models": [], **extra}


def _row(model, kind, config_hash, run_count, f1, config=None):
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO model_registry (model, agent_type, prompt_hash, run_count, failure_count,"
            " avg_f1, avg_cost_usd, avg_throughput_tps, config_json, updated_at)"
            " VALUES (?,?,?,?,0,?,0.01,50,?,?)",
            (model, kind, config_hash, run_count, f1,
             json.dumps(config) if config else None, store.now()))


def _old_version(prompt="An earlier gap prompt."):
    config = {**model_config.build_config("gap", _settings()), "system_prompt": prompt}
    return config, model_config.config_hash(config)


def test_hash_formula_is_unchanged_so_recorded_versions_still_match(client):
    settings = _settings()
    old_formula = json.dumps({
        "prompt_hash": hashlib.sha256(model_config.default_prompt("gap").encode()).hexdigest()[:12],
        "temperature": 0.1, "num_predict": settings.get("num_predict", 1500),
        "num_ctx": settings.get("num_ctx", 12288), "think": None, "provider": "nvidia",
    }, sort_keys=True)
    assert jobs.config_hash("gap", {**settings, "think": None}) == \
        hashlib.sha256(old_formula.encode()).hexdigest()[:12]


def test_each_stored_version_of_an_llm_is_a_separate_candidate(client):
    old_config, old_hash = _old_version()
    current = model_config.current_version("gap", _settings(), LLM)
    _row(LLM, "gap", current["config_hash"], 10, 0.5)
    _row(LLM, "gap", old_hash, 10, 0.9, old_config)

    candidates = llm.version_candidates(_settings(), "gap")
    by_hash = {c["config_hash"]: c for c in candidates}
    assert set(by_hash) == {current["config_hash"], old_hash}
    # Each version is scored on its own row, not whichever row was read last.
    assert by_hash[current["config_hash"]]["stats"]["avg_f1"] == 0.5
    assert by_hash[old_hash]["stats"]["avg_f1"] == 0.9


def test_router_picks_the_better_version_of_the_same_llm(client):
    old_config, old_hash = _old_version()
    current = model_config.current_version("gap", _settings(), LLM)
    _row(LLM, "gap", current["config_hash"], 200, 0.10)
    _row(LLM, "gap", old_hash, 200, 0.95, old_config)

    random.seed(1)
    picks = [llm.route_version(_settings(), "gap")["config_hash"] for _ in range(20)]
    assert picks == [old_hash] * 20


def test_version_without_stored_config_cannot_be_picked(client):
    _row(LLM, "gap", "seeded000000", 200, 0.99)  # no config: cannot be re-run exactly
    current = model_config.current_version("gap", _settings(), LLM)

    candidates = llm.version_candidates(_settings(), "gap")
    assert [c["config_hash"] for c in candidates] == [current["config_hash"]]
    assert candidates[0]["stats"] is None  # current version is unseen


def test_picked_version_runs_with_its_own_config(client):
    old_config, old_hash = _old_version("Use this exact older prompt.")
    version = {"model": LLM, "config_hash": old_hash, "config": old_config}

    run = jobs._run_settings({**_settings(), "gap_version": version}, "gap", LLM)
    assert run["system_prompt"] == "Use this exact older prompt."
    # The run is recorded under the version the router picked.
    assert jobs.config_hash("gap", run) == old_hash


def test_version_is_only_applied_to_the_llm_it_belongs_to(client):
    old_config, old_hash = _old_version()
    version = {"model": LLM, "config_hash": old_hash, "config": old_config}

    run = jobs._run_settings({**_settings(), "gap_version": version}, "gap", OTHER)
    assert run.get("system_prompt") is None
    assert jobs.config_hash("gap", run) == model_config.current_version("gap", _settings(), OTHER)["config_hash"]


def test_registry_stores_the_config_of_each_version(client):
    service = store.list_services()[0]
    config, config_hash = _old_version()
    run_id = store.create_agent_run(service["id"], "gap", "t", LLM)
    store.finish_agent_run(run_id, "completed", {}, system_prompt_hash=config_hash)

    store.upsert_model_registry(LLM, "gap", config_hash, config)
    row = next(r for r in store.list_model_registry() if r["prompt_hash"] == config_hash)
    assert json.loads(row["config_json"]) == config
