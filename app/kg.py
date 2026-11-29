"""Knowledge Graph: extract relationships from a codebase using AST + YAML parsing.

Relationships captured:
  imports        - file imports module
  reads_env      - file reads an env var (os.getenv / os.environ)
  extends        - class inherits from another
  calls_service  - file instantiates a class that looks like a service/client
  documents_env  - README/docs mention an env var name

The reranker uses these edges to boost RAG chunks that are connected
to entities mentioned in the query.
"""
import ast
import re
from pathlib import Path

from .store import connect, _rows

_ENV_RE = re.compile(r'\b([A-Z][A-Z0-9_]{2,})\b')  # ALL_CAPS = likely env var


def _py_edges(rel: str, text: str):
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield rel, "imports", alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            yield rel, "imports_from", node.module or "", node.lineno
        elif isinstance(node, ast.Call):
            # os.getenv("KEY") or os.environ.get("KEY")
            func = node.func
            is_getenv = (
                isinstance(func, ast.Attribute) and
                func.attr in ("getenv", "get") and
                node.args and isinstance(node.args[0], ast.Constant)
            )
            if is_getenv:
                yield rel, "reads_env", str(node.args[0].value), node.lineno
            # ServiceClient() or anything ending in Client/Service/Manager
            if isinstance(func, ast.Name) and re.search(r"(Client|Service|Manager|Handler)$", func.id):
                yield rel, "calls_service", func.id, node.lineno
        elif isinstance(node, ast.ClassDef):
            for base in node.bases:
                if isinstance(base, ast.Name):
                    yield rel, "extends", base.id, node.lineno


def _doc_edges(rel: str, text: str):
    for m in _ENV_RE.finditer(text):
        yield rel, "documents_env", m.group(1), 0


def index_service(service_id: str, repo_path: str) -> int:
    root = Path(repo_path)
    edges = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        if any(part.startswith(".") for part in p.relative_to(root).parts):
            continue
        rel = str(p.relative_to(root))
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if p.suffix == ".py":
            for src, relation, tgt, line in _py_edges(rel, text):
                edges.append((service_id, src, relation, tgt, rel, line))
        elif p.suffix in (".md", ".rst", ".txt", ".yaml", ".yml"):
            for src, relation, tgt, line in _doc_edges(rel, text):
                edges.append((service_id, src, relation, tgt, rel, line))

    with connect() as conn:
        conn.execute("DELETE FROM kg_edges WHERE service_id=?", (service_id,))
        conn.executemany(
            "INSERT INTO kg_edges (service_id, source, relation, target, file_path, line) "
            "VALUES (?,?,?,?,?,?)",
            edges,
        )
    return len(edges)


def rerank(service_id: str, chunks: list[dict], query: str) -> list[dict]:
    """Boost chunks whose files are connected to entities mentioned in the query."""
    if not chunks:
        return chunks
    with connect() as conn:
        edges = _rows(conn, "SELECT * FROM kg_edges WHERE service_id=?", service_id)

    # Collect ALL_CAPS tokens (env vars) and CamelCase tokens (classes/services) from query
    entities = set(_ENV_RE.findall(query))
    entities.update(re.findall(r'\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b', query))

    if not entities:
        return chunks

    # Files directly connected to any query entity
    boosted = set()
    for e in edges:
        if e["target"] in entities or e["source"] in entities:
            boosted.add(e["file_path"])

    # Also boost files that the boosted files import (one hop)
    imported = set()
    for e in edges:
        if e["file_path"] in boosted and e["relation"] in ("imports", "imports_from"):
            imported.add(e["target"].replace(".", "/") + ".py")

    def rank_key(chunk):
        f = chunk["file"]
        if f in boosted:
            return 0
        if f in imported:
            return 1
        return 2

    return sorted(chunks, key=rank_key)


def related_files(service_id: str, entity: str) -> list[str]:
    """Return files connected to entity (env var, class name, module)."""
    with connect() as conn:
        rows = _rows(conn,
            "SELECT DISTINCT file_path FROM kg_edges WHERE service_id=? AND (source=? OR target=?)",
            service_id, entity, entity)
    return [r["file_path"] for r in rows]
