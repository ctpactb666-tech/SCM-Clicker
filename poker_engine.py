"""Server-only no-limit Texas Hold'em. Integers throughout; no rake, 2–9 seats."""
from collections import Counter
from itertools import combinations
import secrets

MAX_SEATS = 9
ROUND_BREAK_SECONDS = 10  # A visible joining window between completed hands.
RANKS = '23456789TJQKA'
SUITS = 'cdhs'
NAMES = ['Старшая карта', 'Пара', 'Две пары', 'Сет', 'Стрит', 'Флеш', 'Фулл-хаус', 'Каре', 'Стрит-флеш']


def rank_five(cards):
    ranks = sorted((RANKS.index(c[0]) + 2 for c in cards), reverse=True)
    counts = Counter(ranks)
    groups = sorted(((count, rank) for rank, count in counts.items()), reverse=True)
    flush = len({c[1] for c in cards}) == 1
    unique = sorted(counts, reverse=True)
    straight = unique[0] if len(unique) == 5 and unique[0] - unique[-1] == 4 else 0
    if unique == [14, 5, 4, 3, 2]:
        straight = 5
    if straight and flush: return (8, straight)
    if groups[0][0] == 4: return (7, groups[0][1], groups[1][1])
    if [g[0] for g in groups] == [3, 2]: return (6, groups[0][1], groups[1][1])
    if flush: return (5, *ranks)
    if straight: return (4, straight)
    if groups[0][0] == 3: return (3, groups[0][1], *sorted((r for r in ranks if r != groups[0][1]), reverse=True))
    pairs = sorted((r for r, n in counts.items() if n == 2), reverse=True)
    if len(pairs) == 2: return (2, *pairs, next(r for r in ranks if r not in pairs))
    if pairs: return (1, pairs[0], *sorted((r for r in ranks if r != pairs[0]), reverse=True))
    return (0, *ranks)


def best_hand(cards):
    if len(cards) not in (5, 6, 7) or len(set(cards)) != len(cards):
        raise ValueError('Некорректный набор карт')
    if any(len(c) != 2 or c[0] not in RANKS or c[1] not in SUITS for c in cards):
        raise ValueError('Некорректная карта')
    return max(rank_five(c) for c in combinations(cards, 5))


def fresh_room(small=25, big=50, turn_seconds=30):
    return {'seats': [None] * MAX_SEATS, 'small': small, 'big': big,
            'turn_seconds': turn_seconds, 'button': -1, 'seq': 0, 'version': 0,
            'hand': None, 'next_deal': 0, 'last_result': None, 'log': []}


def clockwise(indices, after):
    return sorted(indices, key=lambda i: (i - after - 1) % MAX_SEATS)


def seated(room, uid):
    return next((i for i, p in enumerate(room['seats']) if p and p['uid'] == uid), None)


def survivors(hand):
    return [i for i in hand['players'] if i not in hand['folded']]


def movable(room):
    return [i for i in survivors(room['hand']) if room['seats'][i]['stack'] > 0]


def post(room, i, amount):
    h, p = room['hand'], room['seats'][i]
    amount = min(amount, p['stack'])
    p['stack'] -= amount
    h['bets'][i] += amount
    h['total'][i] += amount
    return amount


def deal(room, now, deck=None):
    if room['hand'] or now < room['next_deal']: return False
    players = [i for i, p in enumerate(room['seats']) if p and not p.get('leaving')
               and p['stack'] > 0 and now - p['seen'] < 60]
    if len(players) < 2: return False
    room['button'] = button = clockwise(players, room['button'])[0]
    room['seq'] += 1
    if deck is None:
        deck = [r + s for s in SUITS for r in RANKS]
        secrets.SystemRandom().shuffle(deck)
    else:
        deck = list(deck)
        if len(deck) != 52 or len(set(deck)) != 52:
            raise ValueError('Некорректная колода')
    h = room['hand'] = {'id': room['seq'], 'stage': 'preflop', 'players': players,
        'names': {str(i): room['seats'][i]['name'] for i in players},
        'deck': deck, 'board': [], 'hole': {str(i): [] for i in players},
        'bets': [0] * MAX_SEATS, 'total': [0] * MAX_SEATS, 'folded': [],
        'current': room['big'], 'min_raise': room['big'], 'acted': {},
        'pending': [], 'turn': None, 'deadline': 0, 'started': now}
    order = clockwise(players, button)
    for _ in range(2):
        for i in order: h['hole'][str(i)].append(h['deck'].pop())
    sb = button if len(players) == 2 else order[0]
    bb = order[0] if len(players) == 2 else order[1]
    h['small_seat'], h['big_seat'] = sb, bb
    post(room, sb, room['small']); post(room, bb, room['big'])
    for i in players: room['seats'][i]['action'] = ''
    room['seats'][sb]['action'] = 'Малый блайнд'
    room['seats'][bb]['action'] = 'Большой блайнд'
    h['pending'] = clockwise(movable(room), bb)
    advance(room, now)
    room['version'] += 1
    return True


def finish(room, now, showdown):
    h = room['hand']
    alive = survivors(h)
    awards = {i: 0 for i in h['players']}
    refunds = {}
    ranks = {i: best_hand(h['hole'][str(i)] + h['board']) for i in alive} if showdown else {}
    # Return an unmatched top contribution before building side pots.
    contributions = h['total'][:]
    ordered = sorted(contributions, reverse=True)
    if ordered[0] > ordered[1]:
        i = contributions.index(ordered[0]); refund = ordered[0] - ordered[1]
        refunds[i] = refund
        awards[i] += refund; contributions[i] -= refund
    previous, pots = 0, []
    for level in sorted({x for x in contributions if x > 0}):
        contenders = [i for i in h['players'] if contributions[i] >= level]
        amount = (level - previous) * len(contenders); previous = level
        eligible = [i for i in contenders if i in alive] if showdown else alive
        if not eligible: raise RuntimeError('Poker pot has no eligible owner')
        winners = eligible if not showdown else [i for i in eligible if ranks[i] == max(ranks[j] for j in eligible)]
        share, remainder = divmod(amount, len(winners))
        for n, i in enumerate(clockwise(winners, room['button'])):
            awards[i] += share + (n < remainder)
        pots.append({'amount': amount, 'winners': winners})
    assert sum(awards.values()) == sum(h['total'])
    for i, amount in awards.items(): room['seats'][i]['stack'] += amount
    result = {'id': h['id'], 'at': now, 'board': h['board'][:], 'pot': sum(contributions),
        'showdown': showdown, 'awards': [{'seat': i, 'name': h['names'][str(i)], 'amount': amount - refunds.get(i, 0),
            'combination': NAMES[ranks[i][0]] if i in ranks else 'Без вскрытия'}
            for i, amount in awards.items() if amount > refunds.get(i, 0)], 'pots': pots,
        'refunds': [{'seat': i, 'amount': amount} for i, amount in refunds.items()],
        'revealed': {str(i): h['hole'][str(i)] for i in alive} if showdown else {},
        'player_seats': h['players'][:],
        'participants': [room['seats'][i]['uid'] for i in h['players']],
        'bank_rule': h.get('bank_rule', {'bps': 0, 'minimum': 0}),
        'contributions': contributions}
    room['last_result'] = result
    room['log'] = (room['log'] + [result])[-10:]
    room['hand'] = None
    room['next_deal'] = now + ROUND_BREAK_SECONDS
    room['version'] += 1


def advance(room, now):
    """Resolve completed betting rounds, all-in runouts and fold wins."""
    while room['hand']:
        h = room['hand']; alive = survivors(h)
        if len(alive) == 1:
            finish(room, now, False); return
        active = movable(room)
        h['pending'] = [i for i in h['pending'] if i in active]
        # A lone player with chips cannot bet against opponents who are all-in.
        opponent_target = max((h['bets'][j] for j in alive if not active or j != active[0]), default=0)
        if len(active) <= 1 and (not active or h['bets'][active[0]] >= opponent_target):
            h['pending'] = []
        if h['pending']:
            h['turn'] = h['pending'][0]; h['deadline'] = now + room['turn_seconds']; return
        if h['stage'] == 'river':
            finish(room, now, True); return
        h['deck'].pop()  # burn before each street
        count = 3 if h['stage'] == 'preflop' else 1
        h['board'].extend(h['deck'].pop() for _ in range(count))
        h['stage'] = {'preflop': 'flop', 'flop': 'turn', 'turn': 'river'}[h['stage']]
        h['bets'] = [0] * MAX_SEATS; h['current'] = 0
        h['min_raise'] = room['big']; h['acted'] = {}
        h['pending'] = clockwise(movable(room), room['button'])


def legal(room, i):
    h = room['hand']
    if not h or h['turn'] != i: return None
    p = room['seats'][i]; call = max(0, h['current'] - h['bets'][i])
    reopening = str(i) not in h['acted'] or h['current'] - h['acted'][str(i)] >= h['min_raise']
    can_raise = reopening and len(movable(room)) > 1 and p['stack'] > call
    return {'call': min(call, p['stack']), 'check': call == 0,
        'can_raise': can_raise, 'min_to': h['current'] + h['min_raise'],
        'max_to': h['bets'][i] + p['stack'], 'round_bet': h['bets'][i]}


def act(room, i, action, amount, now):
    h = room['hand']; options = legal(room, i)
    if options is None: raise ValueError('Сейчас ход другого игрока')
    if action not in ('fold', 'check', 'call', 'raise', 'allin'): raise ValueError('Неизвестное действие')
    if action == 'check' and not options['check']: raise ValueError('Нужно уравнять ставку или сбросить карты')
    if action == 'allin':
        if options['max_to'] > h['current']: action, amount = 'raise', options['max_to']
        else: action = 'call'
    if action == 'raise':
        if not options['can_raise']: raise ValueError('Повышение сейчас недоступно')
        if type(amount) is not int or not h['current'] < amount <= options['max_to']:
            raise ValueError('Некорректный размер повышения')
        if amount < options['min_to'] and amount != options['max_to']:
            raise ValueError('Минимум до ' + str(options['min_to']) + ' Е')
        increment = amount - h['current']
        post(room, i, amount - h['bets'][i])
        if increment >= h['min_raise']: h['min_raise'] = increment
        h['current'] = amount
        h['pending'] = clockwise([j for j in movable(room) if j != i and h['bets'][j] < amount], i)
        label = 'Повысил до ' + str(amount)
    else:
        h['pending'] = [j for j in h['pending'] if j != i]
        if action == 'fold': h['folded'].append(i); label = 'Пас'
        elif action == 'call': post(room, i, options['call']); label = 'Уравнял'
        else: label = 'Чек'
    h['acted'][str(i)] = h['current']
    room['seats'][i]['action'] = 'Ва-банк' if room['seats'][i]['stack'] == 0 and action != 'fold' else label
    room['version'] += 1
    advance(room, now)


def fold_leaver(room, i, now):
    h = room['hand']
    if not h or i not in h['players'] or i in h['folded']: return
    # An all-in player remains eligible even after requesting cash-out.
    if room['seats'][i]['stack'] == 0: return
    if h['turn'] == i: act(room, i, 'fold', None, now); return
    deadline = h['deadline']
    h['folded'].append(i); h['pending'] = [j for j in h['pending'] if j != i]
    room['seats'][i]['action'] = 'Пас · выход'
    turn = h['turn']; advance(room, now)
    if room['hand'] and room['hand']['turn'] == turn: room['hand']['deadline'] = deadline
    room['version'] += 1


def tick(room, now):
    # Catch up deterministic timeout actions after restarts, without inventing bets.
    for _ in range(36):
        h = room['hand']
        if not h or now < h['deadline']: break
        i = h['turn']; at = h['deadline']
        act(room, i, 'check' if legal(room, i)['check'] else 'fold', None, at)
        if room['seats'][i]: room['seats'][i]['action'] += ' · таймер'


def current_combination(cards):
    """Best combination from this player's known cards, including preflop.

    Presentation only: it uses the same evaluator as settlement, and never
    considers another player's hole cards or undealt community cards.
    """
    if not 2 <= len(cards) <= 7 or len(cards) != len(set(cards)):
        raise ValueError('Некорректный набор известных карт')
    if any(len(c) != 2 or c[0] not in RANKS or c[1] not in SUITS for c in cards):
        raise ValueError('Некорректная карта')
    if len(cards) >= 5:
        chosen = max(combinations(cards, 5), key=rank_five)
        score = rank_five(chosen)
    else:
        groups = sorted(((n, RANKS.index(r) + 2) for r, n in Counter(c[0] for c in cards).items()), reverse=True)
        if groups[0][0] == 4: score = (7, groups[0][1])
        elif groups[0][0] == 3: score = (3, groups[0][1])
        elif len([n for n, _ in groups if n == 2]) == 2: score = (2, *(r for n, r in groups if n == 2))
        elif groups[0][0] == 2: score = (1, groups[0][1])
        else: score = (0, max(r for _, r in groups))
        chosen = cards
    name = 'Роял-флеш' if score[:2] == (8, 14) else NAMES[score[0]]
    return {'rank': score[0], 'score': list(score), 'name': name,
            'cards': list(chosen), 'available': list(cards), 'complete': len(cards) >= 5}
