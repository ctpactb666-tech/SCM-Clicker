"""Event administration using the bot's active giveaway records."""
import hashlib
import hmac
import json
from party_android_chat import ChatError


def event_proof_token(entry):
    payload = [entry.id, entry.giveaway_id, entry.user_id, int(entry.tickets or 0), entry.receipt_file_id or '']
    return hashlib.sha256(json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def matches_event_proof(entry, token):
    return (isinstance(token,str) and len(token)==64 and
            all(c in '0123456789abcdef' for c in token) and
            hmac.compare_digest(token,event_proof_token(entry)))


def event_directory(db, action, data):
    page = data.get('page', 0)
    if type(page) is not int or not 0 <= page <= 100000:
        raise ChatError('invalid_page', 400)
    giveaway = db.get_active_giveaway()
    if giveaway is None:
        return {'active': False, 'rows': [], 'page': page, 'has_more': False, 'total': 0}
    threshold = max(1, int(giveaway.raffle_threshold or 1))
    if action == 'event_roster':
        # Match build_giveaway_list_text: repeated purchases are combined by user,
        # retaining the name and position of their first confirmed purchase.
        grouped = {}
        for participant in db.get_giveaway_participants(giveaway.id, status='paid'):
            uid = participant.user_id
            if uid not in grouped:
                grouped[uid] = {'name': participant.game_nickname or participant.name or str(uid),
                                'tag': participant.game_tag or '', 'tickets': 0}
            grouped[uid]['tickets'] += int(participant.tickets or 0)
        rows = list(grouped.values())
        for row in rows:
            row['eligible'] = row['tickets'] >= threshold
    else:
        rows = []
        for status in ('pending', 'paid', 'rejected'):
            for participant in db.get_giveaway_participants(giveaway.id, status=status):
                rows.append({'id': participant.id, 'name': participant.game_nickname or participant.name or str(participant.user_id),
                             'tag': participant.game_tag or '', 'tickets': int(participant.tickets or 0),
                             'status': status, 'has_receipt': bool(participant.receipt_file_id),
                             'view_token': event_proof_token(participant) if participant.receipt_file_id else ''})
    size = 25
    pending_count = len(db.get_giveaway_participants(giveaway.id, status='pending'))
    return {'active': True, 'event_id': giveaway.id, 'threshold': threshold, 'pending_count': pending_count,
            'rows': rows[page * size:(page + 1) * size], 'total': len(rows),
            'page': page, 'has_more': (page + 1) * size < len(rows)}


def event_receipt_media(db, data):
    event_id, entry_id = data.get('event_id'), data.get('id')
    if any(type(value) is not int or not 0 < value < 2**31 for value in (event_id, entry_id)):
        raise ChatError('invalid_request', 400)
    event = db.get_active_giveaway()
    if not event or event.id != event_id:
        raise ChatError('stale_selection', 409)
    entry = db.get_giveaway_participant(entry_id)
    if not entry or entry.giveaway_id != event.id or not entry.receipt_file_id:
        raise ChatError('not_found', 404)
    token=data.get('view_token')
    if not matches_event_proof(entry,token):
        raise ChatError('stale_selection', 409)
    return entry.receipt_file_id


def event_review(db, actor, data):
    from sqlalchemy import update
    from models import Giveaway, GiveawayParticipant
    event_id, entry_id = data.get('event_id'), data.get('id')
    if any(type(value) is not int or not 0 < value < 2**31 for value in (event_id, entry_id)):
        raise ChatError('invalid_request', 400)
    if type(data.get('approve')) is not bool or data.get('confirm') is not True:
        raise ChatError('confirmation_required', 400)
    try:
        db._android_check_receipt_admin(actor)
        event = db.db.query(Giveaway).filter_by(id=event_id, is_active=True).with_for_update().first()
        if not event or not db.get_active_giveaway() or db.get_active_giveaway().id != event_id:
            raise ChatError('stale_selection', 409)
        entry = db.db.query(GiveawayParticipant).filter_by(id=entry_id, giveaway_id=event_id).first()
        if not entry or not entry.receipt_file_id:
            raise ChatError('not_found', 404)
        token=data.get('view_token')
        if not matches_event_proof(entry,token):
            raise ChatError('stale_selection', 409)
        user_id, tickets = int(entry.user_id), int(entry.tickets or 0)
        status = 'paid' if data['approve'] else 'rejected'
        changed = db.db.execute(update(GiveawayParticipant).where(
            GiveawayParticipant.id == entry_id,
            GiveawayParticipant.giveaway_id == event_id,
            GiveawayParticipant.status == 'pending',
            GiveawayParticipant.user_id == entry.user_id,
            GiveawayParticipant.tickets == entry.tickets,
            GiveawayParticipant.receipt_file_id == entry.receipt_file_id,
        ).values(status=status)).rowcount
        if changed != 1:
            raise ChatError('stale_selection', 409)
        db._android_collection_audit(actor,'event_review',0,user_id,{'event_id':event_id,'entry_id':entry_id,'status':status})
        db.db.commit()
        return {'event_id':event_id, 'id':entry_id, 'user_id':user_id, 'tickets':tickets, 'status':status}
    except PermissionError as exc:
        raise ChatError('forbidden',403) from exc
    finally:
        db.db.rollback()


def event_finish(db, actor, data):
    """Close only the event the administrator reviewed, preserving its entries."""
    from sqlalchemy import update
    from models import Giveaway
    event_id = data.get('event_id')
    if type(event_id) is not int or not 0 < event_id < 2**31:
        raise ChatError('invalid_request', 400)
    if data.get('confirm') is not True:
        raise ChatError('confirmation_required', 400)
    try:
        db._android_check_receipt_admin(actor)
        event = db.db.query(Giveaway).filter_by(id=event_id, is_active=True).with_for_update().first()
        current = db.get_active_giveaway()
        if not event or not current or current.id != event_id:
            raise ChatError('stale_selection', 409)
        pending = len(db.get_giveaway_participants(event_id, status='pending'))
        if type(data.get('pending_count')) is not int or data['pending_count'] != pending:
            raise ChatError('stale_selection', 409)
        rows = db.get_giveaway_participants(event_id, status='paid')
        threshold = max(1, int(event.raffle_threshold or 1))
        winners = [str(p.game_nickname or p.name or '') for p in rows if int(p.tickets or 0) >= threshold]
        chat_id = int(event.media_chat_id or 0)
        changed = db.db.execute(update(Giveaway).where(Giveaway.id == event_id, Giveaway.is_active.is_(True)).values(is_active=False)).rowcount
        if changed != 1:
            raise ChatError('stale_selection', 409)
        db._android_collection_audit(actor,'event_finish',0,0,{'event_id':event_id,'pending':pending})
        db.db.commit()
        return {'event_id':event_id,'pending':pending,'_chat_id':chat_id,'_eligible_names':winners}
    except PermissionError as exc:
        raise ChatError('forbidden',403) from exc
    finally:
        db.db.rollback()
