from __future__ import annotations
import random
import re
from datetime import datetime, timezone, timedelta
from database import Database
from models import Participant, Settings

ALICE_CODE_PREFIX = "alice_id_"


def ensure_alice_code(db: Database, user_id: int) -> str:
    key = f"{ALICE_CODE_PREFIX}{user_id}"
    existing = db.get_setting(key, "")
    if existing and re.fullmatch(r"\d{5}", existing):
        return existing
    used = {row.value for row in db.db.query(Settings).filter(Settings.key.like(f"{ALICE_CODE_PREFIX}%")).all()}
    for _ in range(1000):
        code = f"{random.randint(0, 99999):05d}"
        if code not in used:
            db.set_setting(key, code)
            return code
    raise RuntimeError("Не удалось выдать уникальный ID Алисы")


def find_by_alice_code(db: Database, code: str):
    code = re.sub(r"\D", "", code)
    if not code: return None
    row = db.db.query(Settings).filter(Settings.key.like(f"{ALICE_CODE_PREFIX}%"), Settings.value == code).first()
    if not row: return None
    try: return db.get_participant(int(row.key[len(ALICE_CODE_PREFIX):]))
    except Exception: return None


def normalize_name(s: str) -> str:
    return re.sub(r"[^a-zа-яё0-9]+", " ", (s or "").lower().replace("ё", "е")).strip()


_TRANSLIT = str.maketrans({
    "а":"a","б":"b","в":"v","г":"g","д":"d","е":"e","ё":"e","ж":"zh","з":"z","и":"i","й":"y","к":"k","л":"l","м":"m","н":"n","о":"o","п":"p","р":"r","с":"s","т":"t","у":"u","ф":"f","х":"kh","ц":"ts","ч":"ch","ш":"sh","щ":"shch","ъ":"","ы":"y","ь":"","э":"e","ю":"yu","я":"ya"})

def translit(s: str) -> str:
    return normalize_name(s).translate(_TRANSLIT)


def find_identity_candidates(db: Database, text: str, limit: int = 5):
    n = normalize_name(text)
    latin = translit(text)
    if not n: return []
    participants = db.db.query(Participant).limit(500).all()
    # Дополнительно проверяем латиницу для русских имён.
    scored = []
    for p in participants:
        fields = [p.name or "", p.game_nickname or "", p.game_tag or ""]
        score = 0
        for f in fields:
            fn = normalize_name(f)
            ft = translit(f)
            if n == fn or latin == ft: score = max(score, 100)
            elif n in fn or latin in ft: score = max(score, 60)
        if score: scored.append((score, p))
    scored.sort(key=lambda x: (-x[0], x[1].id))
    return [p for _, p in scored[:limit]]


ALICE_PENDING_TTL_SECONDS = 10 * 60


def mark_alice_pending(db: Database, user_id: int) -> None:
    """Запоминает момент создания/обновления предварительной заявки Алисы."""
    db.set_setting(f"alice_pending_created_{int(user_id)}", datetime.now(timezone.utc).isoformat())


def clear_alice_pending(db: Database, user_id: int) -> None:
    """Снимает таймер предварительной заявки."""
    db.set_setting(f"alice_pending_created_{int(user_id)}", "")


def alice_pending_age_seconds(db: Database, user_id: int):
    value = db.get_setting(f"alice_pending_created_{int(user_id)}", "")
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    except Exception:
        return None


def alice_pending_expired(db: Database, user_id: int) -> bool:
    age = alice_pending_age_seconds(db, user_id)
    return age is not None and age >= ALICE_PENDING_TTL_SECONDS
