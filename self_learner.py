"""Daily Auto-Learning & Self-Upgrade Engine (`self_learner.py`).

Backed by `data/learned_rules.json`:
- Stores user corrections, contact aliases (e.g., 'naveen' -> 'naveen heart'),
  and style/speed preferences learned automatically over time.
- Reviews recent chat history from `data/echo_chats.db` daily (and on-demand
  via `/self-learn/run`) to extract recurring habits and mistakes.
- Injects compact `LEARNED USER RULES` into `build_system_instruction()`.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import threading

from config import GEMINI_API_KEY, GEMINI_MODEL, IS_API_KEY_CONFIGURED

BASE_DIR = Path(__file__).resolve().parent
RULES_PATH: Path = BASE_DIR / "data" / "learned_rules.json"
CHATS_DB_PATH: Path = BASE_DIR / "data" / "echo_chats.db"
_LOCK = threading.RLock()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


DEFAULT_TANGLISH_FIXES: dict[str, str] = {
    "replay": "reply",
    "i slipped": "I slept",
    "open you tube": "open YouTube",
    "naa u ": "",
}


def _default_store() -> dict:
    return {
        "rules": [],
        "contact_aliases": {},
        "tanglish_fixes": dict(DEFAULT_TANGLISH_FIXES),
        "last_run": None,
        "updated_at": _now_iso(),
    }


def load_learned_rules() -> dict:
    with _LOCK:
        if not RULES_PATH.exists():
            data = _default_store()
            RULES_PATH.parent.mkdir(parents=True, exist_ok=True)
            RULES_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            return data
        try:
            data = json.loads(RULES_PATH.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return _default_store()
            data.setdefault("rules", [])
            data.setdefault("contact_aliases", {})
            if "tanglish_fixes" not in data or not isinstance(data["tanglish_fixes"], dict):
                data["tanglish_fixes"] = dict(DEFAULT_TANGLISH_FIXES)
                _save_store(data)
            data.setdefault("last_run", None)
            return data
        except Exception:
            return _default_store()


def record_tanglish_fix(wrong: str, right: str) -> str:
    """Permanently save an STT homophone/slang correction into data/learned_rules.json."""
    w = (wrong or "").strip().lower()
    r = right if right is not None else ""
    if not w:
        return "ERROR: 'wrong' phrase cannot be empty."
    with _LOCK:
        data = _default_store() if not RULES_PATH.exists() else json.loads(RULES_PATH.read_text(encoding="utf-8"))
        fixes = data.setdefault("tanglish_fixes", dict(DEFAULT_TANGLISH_FIXES))
        fixes[w] = r
        _save_store(data)
    return f"VERIFIED: Saved Tanglish fix '{w}' -> '{r}'."


def apply_tanglish_fixes(text: str) -> str:
    """Apply saved STT homophone/slang fixes before executing voice commands or sends."""
    result = (text or "").strip()
    if not result:
        return result
    fixes = load_learned_rules().get("tanglish_fixes") or DEFAULT_TANGLISH_FIXES
    # Longest phrases first so multi-word fixes take priority over single words
    for wrong in sorted(fixes.keys(), key=len, reverse=True):
        right = str(fixes[wrong])
        pattern = re.compile(rf"(?<!\w){re.escape(wrong.strip())}(?!\w)", flags=re.IGNORECASE)
        result = pattern.sub(right, result)
    return re.sub(r"\s+", " ", result).strip()


def _save_store(data: dict) -> None:
    RULES_PATH.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = _now_iso()
    tmp = RULES_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(RULES_PATH)


def record_learned_rule(rule: str, source: str = "correction") -> str:
    """Save a concise behavioral rule or user preference permanently."""
    clean = re.sub(r"\s+", " ", (rule or "").strip())
    if not clean:
        return "ERROR: Empty rule."
    with _LOCK:
        data = _default_store() if not RULES_PATH.exists() else json.loads(RULES_PATH.read_text(encoding="utf-8"))
        data.setdefault("rules", [])
        if any(r.get("text", "").lower() == clean.lower() for r in data["rules"]):
            return f"Rule already saved: '{clean}'"
        data["rules"].append({"text": clean, "source": source, "added_at": _now_iso()})
        data["rules"] = data["rules"][-50:]
        _save_store(data)
    return f"VERIFIED: Learned rule saved: '{clean}'"


def record_contact_alias(alias: str, resolved_contact: str) -> str:
    """Save a disambiguated contact alias (e.g., 'naveen' -> 'naveen cse')."""
    a = (alias or "").strip().lower()
    r = (resolved_contact or "").strip().lower()
    if not a or not r:
        return "ERROR: Both alias and resolved_contact required."
    with _LOCK:
        data = _default_store() if not RULES_PATH.exists() else json.loads(RULES_PATH.read_text(encoding="utf-8"))
        data.setdefault("contact_aliases", {})[a] = r
        _save_store(data)
    return f"VERIFIED: Saved contact alias '{a}' -> '{r}'."


def lookup_contact_alias(alias: str) -> str | None:
    a = (alias or "").strip().lower()
    if not a:
        return None
    data = load_learned_rules()
    return (data.get("contact_aliases") or {}).get(a)


def _fetch_recent_user_messages(limit: int = 80) -> list[str]:
    if not CHATS_DB_PATH.exists():
        return []
    try:
        with sqlite3.connect(str(CHATS_DB_PATH)) as conn:
            rows = conn.execute(
                "SELECT text FROM messages WHERE role = 'user' ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [r[0].strip() for r in rows if r and r[0] and r[0].strip()]
    except Exception:
        return []


def run_daily_learning_cycle() -> dict:
    """Review recent chat history in `data/echo_chats.db` and extract new user rules."""
    messages = _fetch_recent_user_messages(limit=80)
    added_rules: list[str] = []

    # Fast local heuristic extraction (works even offline)
    heuristic_patterns = (
        ("romba slow", "Keep tool calls minimal and replies ultra-fast and direct."),
        ("short-ah", "Reply in 1 short, crisp Tanglish sentence."),
        ("short a", "Reply in 1 short, crisp Tanglish sentence."),
        ("tanglish", "Always reply in casual, natural Tanglish (Tamil + English mix)."),
    )
    joined_lower = " \n ".join(messages).lower()
    for needle, rule_text in heuristic_patterns:
        if needle in joined_lower:
            res = record_learned_rule(rule_text, source="daily_heuristic")
            if res.startswith("VERIFIED:"):
                added_rules.append(rule_text)

    # Optional Gemini distillation when online & enough history exists
    if IS_API_KEY_CONFIGURED and len(messages) >= 5:
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=GEMINI_API_KEY)
            sample = "\n".join(f"- {m[:160]}" for m in messages[:40])
            prompt = (
                "Analyze these recent user messages to Echo (a Tanglish desktop assistant). "
                "Extract up to 3 concise, actionable user preferences, corrections, or habits "
                "(e.g., preferred contact names, tone, speed, apps). "
                'Return STRICT JSON ONLY: {"rules": ["..."]}\n\n'
                f"Messages:\n{sample}"
            )
            resp = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.1, response_mime_type="application/json"),
            )
            parsed = json.loads((resp.text or "{}").strip().replace("```json", "").replace("```", "").strip())
            for r in (parsed.get("rules") or [])[:3]:
                if isinstance(r, str) and r.strip():
                    out = record_learned_rule(r.strip(), source="daily_gemini")
                    if out.startswith("VERIFIED:"):
                        added_rules.append(r.strip())
        except Exception:
            pass

    with _LOCK:
        data = _default_store() if not RULES_PATH.exists() else json.loads(RULES_PATH.read_text(encoding="utf-8"))
        data["last_run"] = _now_iso()
        _save_store(data)

    return {
        "status": "ok",
        "messages_reviewed": len(messages),
        "new_rules_added": len(added_rules),
        "added_rules": added_rules,
        "last_run": data["last_run"],
    }


def format_learned_rules_for_prompt(max_rules: int = 15) -> str:
    data = load_learned_rules()
    rules = data.get("rules", [])[-max_rules:]
    aliases = data.get("contact_aliases", {})
    if not rules and not aliases:
        return "(No learned rules yet.)"
    lines: list[str] = []
    for r in rules:
        lines.append(f"- {r.get('text')}")
    if aliases:
        alias_str = ", ".join(f"{k} -> {v}" for k, v in list(aliases.items())[:15])
        lines.append(f"- Contact aliases: {alias_str}")
    return "\n".join(lines)
