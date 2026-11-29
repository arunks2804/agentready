"""RAG: chunk repo files and index them with SQLite FTS5 for fast retrieval.

The gap agent calls retrieve() instead of reading whole files.
Only the relevant chunks reach the model, keeping context small.
"""
from pathlib import Path

from .store import connect

CHUNK_LINES = 60
OVERLAP = 10
MAX_RESULTS = 8

_SKIP_SUFFIXES = {".pyc", ".png", ".jpg", ".jpeg", ".ico", ".gz", ".zip",
                  ".whl", ".egg", ".so", ".dylib", ".db", ".sqlite"}


def _chunks(text: str, file_path: str):
    lines = text.splitlines()
    step = CHUNK_LINES - OVERLAP
    for start in range(0, max(1, len(lines)), step):
        end = min(start + CHUNK_LINES, len(lines))
        content = "\n".join(lines[start:end]).strip()
        if content:
            yield file_path, start + 1, end, content
        if end >= len(lines):
            break


def index_service(service_id: str, repo_path: str) -> int:
    """Chunk every text file in repo_path and load into FTS5. Returns chunk count."""
    root = Path(repo_path)
    rows = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if p.suffix in _SKIP_SUFFIXES:
            continue
        if any(part.startswith(".") for part in p.relative_to(root).parts):
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        rel = str(p.relative_to(root))
        for file_path, start, end, content in _chunks(text, rel):
            rows.append((service_id, file_path, start, end, content))

    with connect() as conn:
        conn.execute("DELETE FROM rag_index WHERE service_id=?", (service_id,))
        conn.executemany(
            "INSERT INTO rag_index (service_id, file_path, start_line, end_line, content) "
            "VALUES (?,?,?,?,?)",
            rows,
        )
    return len(rows)


def search(service_id: str, query: str, top_k: int = MAX_RESULTS) -> list[dict]:
    """Return top_k chunks most relevant to query using BM25 ranking."""
    # FTS5 special characters need escaping
    safe = " ".join(
        w for w in query.replace('"', "").split() if w
    ) or query[:100]
    with connect() as conn:
        try:
            rows = conn.execute(
                """SELECT file_path, start_line, end_line, content
                   FROM rag_index
                   WHERE service_id=? AND rag_index MATCH ?
                   ORDER BY rank LIMIT ?""",
                (service_id, safe, top_k),
            ).fetchall()
        except Exception:
            # Fall back to LIKE search if FTS query syntax fails
            rows = conn.execute(
                """SELECT file_path, start_line, end_line, content
                   FROM rag_index
                   WHERE service_id=? AND content LIKE ?
                   LIMIT ?""",
                (service_id, f"%{query[:80]}%", top_k),
            ).fetchall()
    return [
        {"file": r[0], "start": r[1], "end": r[2], "content": r[3]}
        for r in rows
    ]


def format_results(chunks: list[dict]) -> str:
    if not chunks:
        return "No relevant chunks found."
    parts = []
    for c in chunks:
        parts.append(f"--- {c['file']} lines {c['start']}-{c['end']} ---\n{c['content']}")
    return "\n\n".join(parts)
