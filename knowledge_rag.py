"""Lightweight BM25/keyword RAG search over EchoDriver's `knowledge/` folder.

Indexes `.md`, `.txt`, and `.json` files lazily on first search (skipping `.git`,
`node_modules`, venvs, caches, binaries, and huge files > 2 MB) so server startup
stays instant while Echo can read real docs and reference files at runtime.
"""

from collections import Counter
import json
import math
from pathlib import Path
import re
import threading

KNOWLEDGE_DIR: Path = Path(__file__).resolve().parent / "knowledge"
ALLOWED_EXTENSIONS = {".md", ".txt", ".json"}
SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".cache",
}
MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MB
CHUNK_CHARS = 900
CHUNK_OVERLAP = 150

_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_INDEX_LOCK = threading.Lock()
_INDEX: list[dict] | None = None
_DOC_FREQ: dict[str, int] = {}
_AVG_LEN: float = 1.0


def _tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN_RE.findall(text.lower()) if len(t) > 1]


def _chunk_text(text: str) -> list[str]:
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= CHUNK_CHARS:
        return [cleaned]
    chunks: list[str] = []
    start = 0
    while start < len(cleaned):
        end = min(len(cleaned), start + CHUNK_CHARS)
        chunks.append(cleaned[start:end].strip())
        if end >= len(cleaned):
            break
        start = max(start + 1, end - CHUNK_OVERLAP)
    return chunks


def _should_skip_path(path: Path) -> bool:
    for part in path.parts:
        if part.lower() in SKIP_DIRS:
            return True
    return False


def _extract_json_chunks(raw_text: str) -> list[str]:
    """Parse JSON files cleanly into readable searchable chunks (list/dict aware)."""
    try:
        parsed = json.loads(raw_text)
    except Exception:
        return _chunk_text(raw_text)

    chunks: list[str] = []
    if isinstance(parsed, list):
        for item in parsed:
            if isinstance(item, dict):
                # Format Tanglish example objects cleanly for BM25 ranking
                if "tanglish_input" in item or "reply" in item:
                    parts = [
                        f"User: {item.get('tanglish_input', item.get('user', ''))}",
                        f"Intent: {item.get('intent', item.get('action', ''))}",
                        f"Tool: {item.get('tool', '')}",
                        f"Reply: {item.get('reply', '')}",
                    ]
                    chunks.append(" | ".join(p for p in parts if not p.endswith(": ")))
                else:
                    chunks.append(json.dumps(item, ensure_ascii=False)[:CHUNK_CHARS])
            else:
                chunks.append(str(item)[:CHUNK_CHARS])
        return [c for c in chunks if c.strip()]

    if isinstance(parsed, dict):
        return _chunk_text(json.dumps(parsed, indent=1, ensure_ascii=False))

    return _chunk_text(str(parsed))


def _load_tanglish_examples_fast() -> list[dict]:
    """Load `knowledge/tanglish_examples.json` directly (<1ms, no repo scan)."""
    ex_path = KNOWLEDGE_DIR / "tanglish_examples.json"
    if not ex_path.exists():
        return []
    try:
        data = json.loads(ex_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def get_top_tanglish_examples(query: str = "", top_k: int = 5) -> str:
    """Return top relevant Tanglish examples for prompt injection (instant, no full index scan)."""
    examples = _load_tanglish_examples_fast()
    if not examples:
        return ""

    q_tokens = set(_tokenize(query or ""))
    if not q_tokens:
        selected = examples[:top_k]
    else:
        scored = []
        for idx, item in enumerate(examples):
            hay = " ".join(
                str(item.get(k, "")) for k in ("tanglish_input", "intent", "tool", "category", "reply")
            )
            overlap = len(q_tokens & set(_tokenize(hay)))
            scored.append((overlap, -idx, item))
        scored.sort(reverse=True)
        selected = [item for _, _, item in scored[:top_k]]

    lines = []
    for item in selected:
        u = str(item.get("tanglish_input", item.get("user", ""))).strip()
        t = str(item.get("tool", item.get("action", ""))).strip()
        r = str(item.get("reply", "")).strip()
        if u and r:
            lines.append(f'- User: "{u}" -> Tool: `{t}` | Reply: "{r}"')
    return "\n".join(lines)


def _build_index() -> None:
    global _INDEX, _DOC_FREQ, _AVG_LEN
    chunks: list[dict] = []
    doc_freq: dict[str, int] = {}

    if not KNOWLEDGE_DIR.exists():
        _INDEX = []
        _DOC_FREQ = {}
        _AVG_LEN = 1.0
        return

    for file_path in KNOWLEDGE_DIR.rglob("*"):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() not in ALLOWED_EXTENSIONS:
            continue
        if _should_skip_path(file_path.relative_to(KNOWLEDGE_DIR)):
            continue
        try:
            if file_path.stat().st_size > MAX_FILE_BYTES:
                continue
            text = file_path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue

        rel_path = str(file_path.relative_to(KNOWLEDGE_DIR)).replace("\\", "/")
        raw_chunks = (
            _extract_json_chunks(text)
            if file_path.suffix.lower() == ".json"
            else _chunk_text(text)
        )
        for idx, chunk in enumerate(raw_chunks):
            tokens = _tokenize(f"{rel_path} {chunk}")
            if not tokens:
                continue
            tf = Counter(tokens)
            for term in tf.keys():
                doc_freq[term] = doc_freq.get(term, 0) + 1
            chunks.append(
                {
                    "source": rel_path,
                    "chunk_idx": idx,
                    "text": chunk,
                    "tf": tf,
                    "len": len(tokens),
                }
            )

    _INDEX = chunks
    _DOC_FREQ = doc_freq
    _AVG_LEN = (sum(c["len"] for c in chunks) / len(chunks)) if chunks else 1.0


def _ensure_index() -> None:
    if _INDEX is not None:
        return
    with _INDEX_LOCK:
        if _INDEX is None:
            _build_index()


def search_knowledge(query: str, top_k: int = 5) -> str:
    """Search EchoDriver's local `knowledge/` docs & reference files using BM25 keyword ranking.

    Args:
        query: Search query (e.g., 'windows ms-settings wifi', 'gemini function calling', 'tanglish').
        top_k: Maximum number of matching snippets to return (default 5).
    """
    q_tokens = _tokenize(query or "")
    if not q_tokens:
        return "ERROR: Empty knowledge search query."

    _ensure_index()
    if not _INDEX:
        return "No indexable documents found inside knowledge/."

    n_docs = len(_INDEX)
    k1 = 1.5
    b = 0.75
    scored: list[tuple[float, dict]] = []

    for doc in _INDEX:
        score = 0.0
        dl = doc["len"]
        tf = doc["tf"]
        for term in q_tokens:
            freq = tf.get(term, 0)
            if not freq:
                continue
            df = _DOC_FREQ.get(term, 0)
            idf = math.log(1 + (n_docs - df + 0.5) / (df + 0.5))
            denom = freq + k1 * (1 - b + b * (dl / _AVG_LEN))
            score += idf * (freq * (k1 + 1) / denom)
        if score > 0:
            scored.append((score, doc))

    if not scored:
        return f"No knowledge snippets matched '{query}'."

    scored.sort(key=lambda pair: pair[0], reverse=True)
    limit = max(1, min(int(top_k), 10))
    lines = [f"VERIFIED: Top {min(limit, len(scored))} knowledge match(es) for '{query}':"]
    for rank, (score, doc) in enumerate(scored[:limit], 1):
        snippet = re.sub(r"\s+", " ", doc["text"]).strip()
        if len(snippet) > 360:
            snippet = snippet[:360] + "..."
        lines.append(f"{rank}. [{doc['source']}] (score={score:.2f}) {snippet}")
    return "\n".join(lines)


RAG_TOOLS = [search_knowledge]
