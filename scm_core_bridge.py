"""SCM Core bridge for SCM Clicker.

Read-only integration layer over the existing SCM Party Bot database.
It intentionally does not invent E-Cash data: E-Cash belongs to SCM Clicker/Core.
The bridge exposes normalized user/profile/statistics data for a future Mini App
or API layer while preserving the bot's existing collection logic.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, asdict
from typing import Optional, Dict, Any, List

from models import SessionLocal, Participant, UserRatingStats, PlusPoint, SalariedAdmin, Settings


ROOT_ADMINS = {
    int(x.strip()) for x in os.getenv("SCM_ROOT_ADMINS", os.getenv("ADMIN_IDS", "")).split(",")
    if x.strip().isdigit()
}


@dataclass
class PlayerProfile:
    user_id: int
    name: str
    username: Optional[str]
    game_nickname: Optional[str]
    game_tag: Optional[str]
    role: str
    is_admin: bool
    e_points: int
    rating: Dict[str, int]


def _admin_ids(db) -> set:
    ids=set(ROOT_ADMINS)
    row=db.query(Settings).filter_by(key='dynamic_admin_ids').first()
    if row and row.value:
        ids.update(int(x.strip()) for x in str(row.value).split(',') if x.strip().lstrip('-').isdigit())
    return ids

def _is_admin(db, user_id: int) -> bool:
    return user_id in _admin_ids(db)

def _points_chat_id(db) -> int:
    for key in ('plus_points_chat_id','welcome_chat_id'):
        row=db.query(Settings).filter_by(key=key).first()
        if row and str(row.value).strip().lstrip('-').isdigit(): return int(row.value)
    raw=os.getenv('REQUIRED_CHAT_ID','0')
    return int(raw) if str(raw).strip().lstrip('-').isdigit() else 0

def _points_balance(db, user_id: int) -> int:
    q=db.query(PlusPoint).filter(PlusPoint.receiver_id == user_id)
    cid=_points_chat_id(db)
    if cid:q=q.filter(PlusPoint.chat_id==cid)
    return sum(int(r.amount or 0) for r in q.all())


def get_player_profile(user_id: int) -> Optional[Dict[str, Any]]:
    """Return a normalized player profile using the bot as source of truth."""
    db = SessionLocal()
    try:
        p = db.query(Participant).filter(Participant.user_id == user_id).first()
        if not p:
            return None
        rating = db.query(UserRatingStats).filter(UserRatingStats.user_id == user_id).first()
        is_admin = _is_admin(db, user_id)
        profile = PlayerProfile(
            user_id=p.user_id,
            name=p.name,
            username=p.username,
            game_nickname=p.game_nickname,
            game_tag=p.game_tag,
            role="ROOT_SUPERADMIN" if user_id in ROOT_ADMINS else ("MODERATOR" if is_admin else "USER"),
            is_admin=is_admin,
            e_points=_points_balance(db, user_id),
            rating={
                "times_donat": int(rating.times_donat or 0) if rating else 0,
                "times_ruby": int(rating.times_ruby or 0) if rating else 0,
                "times_guest": int(rating.times_guest or 0) if rating else 0,
                "tickets_total": int(rating.tickets_total or 0) if rating else 0,
                "ruby_total": int(rating.ruby_total or 0) if rating else 0,
            },
        )
        return asdict(profile)
    finally:
        db.close()


def leaderboard(limit: int = 100) -> List[Dict[str, Any]]:
    """Leaderboard excluding ROOT/ADMIN and salaried admin accounts."""
    db = SessionLocal()
    try:
        totals: Dict[int, int] = {}
        cid=_points_chat_id(db)
        q=db.query(PlusPoint)
        if cid:q=q.filter(PlusPoint.chat_id==cid)
        for row in q.all():
            totals[row.receiver_id] = totals.get(row.receiver_id, 0) + int(row.amount or 0)
        salaried = {x.user_id for x in db.query(SalariedAdmin).all()}
        rows = []
        for user_id, points in totals.items():
            if user_id in ROOT_ADMINS or user_id in salaried:
                continue
            p = db.query(Participant).filter(Participant.user_id == user_id).first()
            if not p:
                continue
            rows.append({
                "user_id": user_id,
                "name": p.name,
                "username": p.username,
                "game_nickname": p.game_nickname,
                "game_tag": p.game_tag,
                "e_points": points,
            })
        rows.sort(key=lambda x: (-x["e_points"], x["user_id"]))
        for i, row in enumerate(rows[:limit], 1):
            row["position"] = i
        return rows[:limit]
    finally:
        db.close()
