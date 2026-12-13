"""Read-only bot points list for native staff, using the same group ledger."""
from party_android_chat import ChatError


def scm_stats(db):
    """The same first-collection statistics presented by the bot's admin menu."""
    from config import config
    from models import ParticipantRole
    participants = db.get_all_participants()
    def limit(key, default):
        try:
            return int(db.get_setting(key, '') or default)
        except ValueError:
            return default
    is_open = db.get_setting('collection_open', '0') == '1'
    return {
        'collection_open': is_open,
        'participants': len(participants),
        'dealers': sum(p.role == ParticipantRole.DONAT for p in participants),
        'sponsors': sum(p.role == ParticipantRole.RUBY for p in participants),
        'guests': sum(p.role == ParticipantRole.GUEST for p in participants),
        'max_dealers': limit('max_donat', config.MAX_DONAT),
        'max_sponsors': limit('max_ruby', config.MAX_RUBY),
        'tickets': sum(p.tickets or 0 for p in participants),
        'diamonds': sum(p.ruby_amount or 0 for p in participants),
        'revenue': db.get_stat('total_revenue') if is_open else 0,
        'registrations': db.get_stat('total_registrations') if is_open else 0,
    }


def points_list(db, data):
    from config import config
    page = data.get('page', 0)
    if type(page) is not int or not 0 <= page <= 100000:
        raise ChatError('invalid_page', 400)
    raw = db.get_setting('welcome_chat_id', '')
    try:
        chat_id = int(raw) if raw else int(config.REQUIRED_CHAT_ID_INT or 0)
    except (ValueError, TypeError):
        chat_id = int(config.REQUIRED_CHAT_ID_INT or 0)
    if not chat_id:
        raise ChatError('group_not_configured', 409)
    totals = db.get_all_plus_totals(chat_id)
    entries = sorted(((uid, points) for uid, points in totals.items() if points != 0),
                     key=lambda item: (-item[1], item[0]))
    size = 30
    rows = []
    for position, (uid, points) in enumerate(entries[page*size:(page+1)*size], page*size+1):
        member = db.get_chat_member_activity(chat_id, uid)
        participant = db.get_participant(uid)
        name = ('@' + member.username if member and member.username else
                member.full_name if member and member.full_name else
                participant.name if participant and participant.name else str(uid))
        rows.append({'rank':position,'uid':uid,'name':name,'points':points})
    return {'rows':rows,'total':len(entries),'page':page,'has_more':(page+1)*size<len(entries)}
