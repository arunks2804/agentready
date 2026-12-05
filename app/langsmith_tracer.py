"""Optional LangSmith tracing for AgentReady agent runs.

Creates one LangSmith trace per agent run, with one child run per step.
Silently does nothing when the LangSmith key is absent or the SDK fails.
"""
import subprocess
import uuid
from datetime import datetime, timezone


def _keychain_key() -> str:
    import os
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-a", "langsmith", "-s", "agentready-langsmith", "-w"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except Exception:
        pass
    return os.environ.get("LANGSMITH_API_KEY", "")


def has_key() -> bool:
    return bool(_keychain_key())


class Tracer:
    """Wraps a LangSmith trace for one agent run.

    Usage:
        t = Tracer("gap — payments-service", {"service": "payments-service"})
        t.step(entry)         # call for each record() entry
        url = t.finish(...)   # returns trace URL or None
    """

    def __init__(self, name: str, inputs: dict):
        self._client = None
        self._run_id: str | None = None
        key = _keychain_key()
        if not key:
            return
        try:
            from langsmith import Client
            self._client = Client(api_key=key)
            self._run_id = str(uuid.uuid4())
            self._client.create_run(
                id=self._run_id,
                name=name,
                run_type="chain",
                inputs=inputs,
                project_name="agentready",
                start_time=datetime.now(timezone.utc),
            )
        except Exception:
            self._client = None
            self._run_id = None

    def step(self, entry: dict):
        if not self._client or not self._run_id:
            return
        try:
            child_id = str(uuid.uuid4())
            tool = entry.get("tool") or "think"
            self._client.create_run(
                id=child_id,
                name=f"Step {entry.get('step', '?')}: {tool}",
                run_type="tool" if entry.get("tool") else "llm",
                inputs={k: v for k, v in entry.items() if k not in ("result",)},
                parent_run_id=self._run_id,
                start_time=datetime.now(timezone.utc),
            )
            self._client.update_run(
                child_id,
                outputs={"result": str(entry.get("result", entry.get("note", "")))[:2000]},
                end_time=datetime.now(timezone.utc),
            )
        except Exception:
            pass

    def log_eval(self, precision: float, recall: float, f1: float,
                 tp: int, fp: int, fn: int, gt_count: int) -> None:
        """Patch the finished run with eval scores (called after finish())."""
        if not self._client or not self._run_id:
            return
        try:
            self._client.update_run(
                self._run_id,
                outputs={
                    "eval_precision": precision,
                    "eval_recall": recall,
                    "eval_f1": f1,
                    "eval_tp": tp,
                    "eval_fp": fp,
                    "eval_fn": fn,
                    "eval_gt_count": gt_count,
                },
            )
        except Exception:
            pass

    def finish(self, status: str, totals: dict, error: str | None = None) -> str | None:
        """Finalise the trace and return a shareable URL, or None on failure."""
        if not self._client or not self._run_id:
            return None
        try:
            self._client.update_run(
                self._run_id,
                outputs={
                    "status": status,
                    "model": totals.get("model", ""),
                    "prompt_tokens": totals.get("prompt_tokens", 0),
                    "completion_tokens": totals.get("completion_tokens", 0),
                },
                error=error,
                end_time=datetime.now(timezone.utc),
            )
        except Exception:
            return None
        try:
            return self._client.share_run(self._run_id)
        except Exception:
            pass
        try:
            run = self._client.read_run(self._run_id)
            return getattr(run, "url", None)
        except Exception:
            return None
