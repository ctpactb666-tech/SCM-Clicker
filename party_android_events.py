"""Read-only event administration using the bot's active giveaway records."""
from party_android_chat import ChatError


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
                             'status': status, 'has_receipt': bool(participant.receipt_file_id)})
    size = 25
    return {'active': True, 'event_id': giveaway.id, 'threshold': threshold,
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
    return entry.receipt_file_id
