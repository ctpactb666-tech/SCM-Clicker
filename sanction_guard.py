"""Transaction-level sanction check shared by SCM games.

Call after acquiring the existing wallet/writer lock before mutating game state.
Explicit model arguments allow isolated tests to use their own database schema.
"""

def sanctioned(db, uid, block_model, settings_model):
    uid = abs(int(uid))
    return bool(
        db.query(block_model.user_id).filter_by(user_id=uid).first()
        or db.query(settings_model.key).filter_by(key=f"manual_sanction_pending:{uid}").first()
    )
