"""Compress long agent message histories to stay within context window.

Called at the start of each step in run_loop. When the message list grows
beyond COMPRESS_AFTER, the middle section is replaced with a short summary
so the model never loses early findings but the context stays manageable.
"""
from . import llm

COMPRESS_AFTER = 14   # total messages before compression kicks in
KEEP_TAIL = 6         # always keep this many recent messages intact

_SYSTEM = (
    "You are a concise summarizer for an AI agent. "
    "Summarize the agent steps below in 4-6 sentences. "
    "Be specific: name the files read, the checks run, and any problems found. "
    "Do not invent information."
)


def maybe_compress(messages: list, settings: dict, model: str, totals: dict | None = None) -> list:
    """Return a (possibly compressed) copy of messages. Never modifies in place."""
    if len(messages) <= COMPRESS_AFTER:
        return messages

    # Layout: [system, first_user, ...middle..., ...tail]
    head = messages[:2]
    tail = messages[-KEEP_TAIL:]
    middle = messages[2: len(messages) - KEEP_TAIL]

    if not middle:
        return messages

    text = "\n".join(
        f"{m['role'].upper()}: {str(m.get('content') or '')[:300]}"
        for m in middle
    )
    reply = llm.chat(
        settings, model,
        [{"role": "system", "content": _SYSTEM},
         {"role": "user", "content": f"Agent steps to summarize:\n\n{text}"}],
        [],
    )
    usage = reply.get("usage", {})
    if totals is not None:
        totals["prompt_tokens"] = totals.get("prompt_tokens", 0) + usage.get("prompt_tokens", 0)
        totals["completion_tokens"] = totals.get("completion_tokens", 0) + usage.get("completion_tokens", 0)

    summary = reply.get("message", {}).get("content") or "Earlier steps completed — see findings above."
    summary_msg = {"role": "user", "content": f"[Compressed summary of earlier steps: {summary}]"}
    return [*head, summary_msg, *tail]
