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
                rows.append({'name': participant.game_nickname or participant.name or str(participant.user_id),
                             'tag': participant.game_tag or '', 'tickets': int(participant.tickets or 0),
                             'status': status, 'has_receipt': bool(participant.receipt_file_id)})
    size = 25
    return {'active': True, 'event_id': giveaway.id, 'threshold': threshold,
            'rows': rows[page * size:(page + 1) * size], 'total': len(rows),
            'page': page, 'has_more': (page + 1) * size < len(rows)}
