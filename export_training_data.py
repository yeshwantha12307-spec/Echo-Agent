"""Export EchoDriver Tanglish training data for Unsloth LoRA fine-tuning.

Merges:
  1. `knowledge/tanglish_examples.json`
  2. Real conversations from `data/echo_chats.db`
  3. `data/learned_rules.json` (`rules`, `tanglish_fixes`, `contact_aliases`)

Outputs:
  `data/echo_tanglish_train.jsonl` in standard Chat/ShareGPT JSONL format
  ready for Unsloth (`Qwen2.5-3B` / `Llama-3.2-3B` -> Ollama GGUF).

Usage:
    python export_training_data.py
"""

import json
from pathlib import Path
import sqlite3

BASE_DIR = Path(__file__).resolve().parent
EXAMPLES_PATH = BASE_DIR / "knowledge" / "tanglish_examples.json"
CHATS_DB_PATH = BASE_DIR / "data" / "echo_chats.db"
RULES_PATH = BASE_DIR / "data" / "learned_rules.json"
OUTPUT_PATH = BASE_DIR / "data" / "echo_tanglish_train.jsonl"

SYSTEM_PROMPT = (
    "You are Echo (EchoDriver), a fast, friendly Tamil Nadu Tanglish desktop AI assistant. "
    "Respond strictly in crisp Roman-script Tanglish (1-2 short lines, movie-subtitle style)."
)


def _make_sample(user_text: str, assistant_text: str, source: str) -> dict:
    return {
        "source": source,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_text.strip()},
            {"role": "assistant", "content": assistant_text.strip()},
        ],
    }


def _load_examples() -> list[dict]:
    samples: list[dict] = []
    if not EXAMPLES_PATH.exists():
        return samples
    data = json.loads(EXAMPLES_PATH.read_text(encoding="utf-8"))
    if isinstance(data, list):
        for item in data:
            u = str(item.get("tanglish_input", item.get("user", ""))).strip()
            r = str(item.get("reply", "")).strip()
            if u and r:
                samples.append(_make_sample(u, r, "tanglish_examples"))
    return samples


def _load_chat_turns() -> list[dict]:
    samples: list[dict] = []
    if not CHATS_DB_PATH.exists():
        return samples
    with sqlite3.connect(str(CHATS_DB_PATH)) as conn:
        rows = conn.execute(
            "SELECT session_id, role, text FROM messages ORDER BY session_id ASC, id ASC"
        ).fetchall()

    prev_session = None
    pending_user = None
    for sid, role, text in rows:
        if sid != prev_session:
            prev_session = sid
            pending_user = None
        clean = (text or "").strip()
        if not clean:
            continue
        if role == "user":
            pending_user = clean
        elif role == "echo" and pending_user:
            samples.append(_make_sample(pending_user, clean, "echo_chats_db"))
            pending_user = None
    return samples


def _load_learned_rules() -> list[dict]:
    samples: list[dict] = []
    if not RULES_PATH.exists():
        return samples
    data = json.loads(RULES_PATH.read_text(encoding="utf-8"))

    for rule in data.get("rules") or []:
        rule_text = str(rule.get("text", "")).strip() if isinstance(rule, dict) else str(rule).strip()
        if rule_text:
            samples.append(
                _make_sample(
                    "Remember this preference for future replies.",
                    f"Sari machi, note pannitten: {rule_text}",
                    "learned_rule",
                )
            )

    for wrong, right in (data.get("tanglish_fixes") or {}).items():
        if wrong.strip():
            samples.append(
                _make_sample(
                    f"Voice STT wrote '{wrong.strip()}'. What should it mean?",
                    f"Adhu '{right.strip()}' nu fix panniduven machi." if right.strip() else f"'{wrong.strip()}' filler word-a remove panniduven machi.",
                    "tanglish_fix",
                )
            )

    for alias, target in (data.get("contact_aliases") or {}).items():
        if alias.strip() and target.strip():
            samples.append(
                _make_sample(
                    f"'{alias.strip()}' nu sonna endha contact?",
                    f"'{alias.strip()}' -> '{target.strip()}' contact dhaan machi.",
                    "contact_alias",
                )
            )
    return samples


def export_training_data() -> dict:
    examples = _load_examples()
    chats = _load_chat_turns()
    rules = _load_learned_rules()
    all_samples = examples + chats + rules

    # Deduplicate by (user, assistant)
    seen: set[tuple[str, str]] = set()
    unique: list[dict] = []
    for s in all_samples:
        key = (s["messages"][1]["content"].lower(), s["messages"][2]["content"].lower())
        if key not in seen:
            seen.add(key)
            unique.append(s)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_PATH.open("w", encoding="utf-8") as f:
        for row in unique:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    summary = {
        "output": str(OUTPUT_PATH),
        "total_samples": len(unique),
        "from_examples": len(examples),
        "from_chats_db": len(chats),
        "from_learned_rules": len(rules),
    }
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == "__main__":
    export_training_data()
