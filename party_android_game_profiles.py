"""Native access to the existing Telegram-linked alternate game profile."""
from party_android_chat import ChatError

def profile_list(db, uid):
    from account_access import registered_identity
    profiles=[]
    for slot, profile in ((1,uid),(2,-uid)):
        pair=registered_identity(db.db,profile)
        if pair: profiles.append(dict(slot=slot,nickname=pair[0],tag=pair[1]))
    return dict(active=2 if db.android_guest_profile(uid)<0 else 1, profiles=profiles)

def handle(db, uid, action, data):
    from account_access import native_access_reason, registered_identity
    from models import Participant, ParticipantRole, Settings, NicknameRegistry
    from sqlalchemy import func
    from sqlalchemy.exc import IntegrityError
    if action=='game_profiles':
        if native_access_reason(db.db,uid): raise ChatError('access_denied',403)
        return profile_list(db,uid)
    db._lock_primary_collection_capacity()
    if native_access_reason(db.db,uid): raise ChatError('access_denied',403)
    if action=='game_profile_create':
        nick,tag=data.get('nickname'),data.get('tag')
        if not isinstance(nick,str) or not isinstance(tag,str): raise ChatError('invalid_profile')
        nick,tag=nick.strip(),tag.strip()
        if not 1<=len(nick)<=30 or not 1<=len(tag)<=20 or any(ord(ch)<32 for ch in nick+tag):
            raise ChatError('invalid_profile')
        if db.get_second_profile(uid): raise ChatError('second_profile_exists',409)
        if db.get_participant_by_tag(tag) or db.db.query(NicknameRegistry).filter(func.lower(NicknameRegistry.game_tag)==tag.lower()).first():
            raise ChatError('tag_taken',409)
        primary=db.get_participant(uid)
        pair=registered_identity(db.db,uid)
        db.db.add(Participant(user_id=-uid,name=(primary.name if primary else pair[0]),username=(primary.username if primary else None),game_nickname=nick,game_tag=tag,role=ParticipantRole.PENDING,tickets=0,ruby_amount=0,total_price=0))
        slot=2
    elif action=='game_profile_switch':
        slot=data.get('slot')
        if type(slot) is not int or slot not in (1,2): raise ChatError('invalid_profile')
        if not registered_identity(db.db,uid if slot==1 else -uid): raise ChatError('profile_not_found',404)
    else: raise ChatError('unknown_action',404)
    key=f'active_profile_{uid}'
    setting=db.db.query(Settings).filter_by(key=key).first()
    if setting: setting.value=str(slot)
    else: db.db.add(Settings(key=key,value=str(slot)))
    try: db.db.commit()
    except IntegrityError as exc:
        db.db.rollback()
        raise ChatError('profile_conflict',409) from exc
    type(db)._settings_cache.pop(key,None)
    return profile_list(db,uid)
