"""SCM Slots v2: fixed 64-stop reels, left-to-right line pays and exact RTP.

Ordinary payouts include the line stake. The progressive component is 4% of
all stakes; it is not a commission deducted from the displayed payout.
"""
from fractions import Fraction
from collections import Counter

MATH_VERSION = "scm-reels-64-v2"
REEL_SIZE = 64
TICKETS = REEL_SIZE ** 3
JACKPOT_CONTRIBUTION_PERCENT = 4
SYMBOL_COUNTS = {"🍋":34,"🍒":8,"🔔":12,"💎":6,"SCM★":2,"SCM":2}
REELS = (
    ('🍋', '🍋', '🍋', '🍋', '🔔', '💎', '🔔', '💎', '🍋', '🔔', '🍋', '🍒', '🍒', 'SCM★', '🔔', '🍋', '🍋', '🔔', '🍒', '🍋', '🍋', '🍋', '🍒', '🍒', '🍋', '🍒', '💎', '🍋', '🔔', '🍒', '🍋', '🔔', '🍋', '💎', '🍋', '💎', 'SCM', '🍋', '🔔', 'SCM', '🍋', '🍒', '💎', '🍋', '🔔', '🔔', '🍋', '🍋', '🍋', '🍋', '🔔', 'SCM★', '🍋', '🍋', '🔔', '🍋', '🍋', '🍋', '🍋', '🍋', '🍋', '🍋', '🍋', '🍋'),
    ('SCM★', '🍋', '💎', '💎', '🔔', '🍋', '🍋', '🍋', '🍋', '🍋', '🍋', '🍒', '🔔', '🍋', '🍋', '🍋', '🍋', '🍒', '🔔', '🍋', '🍋', '💎', 'SCM', '🔔', '🍋', '💎', '💎', '🔔', '🔔', '🍋', '🍒', '🔔', '🍋', '🍒', '🍋', '🍋', '🍒', '🍋', '🔔', '🍋', '🍋', '🍋', '🍋', '🍋', 'SCM', '🍋', '🍒', '🔔', '🔔', '🍋', '💎', '🍋', '🍋', '🍋', '🔔', '🍒', '🍋', '🍋', '🍋', '🔔', '🍋', '🍋', '🍒', 'SCM★'),
    ('🍋', '🍋', '💎', '🔔', '🍒', '🍒', '🍋', '🍋', 'SCM', '🍋', 'SCM★', '🍋', '🍋', '🔔', '🍋', '🔔', '🍒', '🍋', '🍋', '🍋', 'SCM', '🍋', '🔔', '🍋', '🍋', '🍋', 'SCM★', '🍋', '🍋', '🍋', '🍋', '💎', '🍋', '🍋', '🍋', '🔔', '🍒', '🍒', '🍒', '🍋', '💎', '🍋', '🔔', '🍒', '🔔', '🍒', '🍋', '🍋', '🍋', '🔔', '🍋', '🔔', '🍋', '🔔', '💎', '🍋', '🍋', '🍋', '🍋', '🔔', '🔔', '🍋', '💎', '💎'),
)

# id, exact centre-line combinations, gross payout basis points, title, display pattern
_PAID = (
    ("cherry_one", 8*56*64, 10000, "Первая вишня ×1", ("🍒", "не 🍒", "любой")),
    ("cherry_two", 8*8*56, 50000, "Две первые вишни ×5", ("🍒", "🍒", "не 🍒")),
    ("cherry_three", 8**3, 200000, "Три вишни ×20", ("🍒", "🍒", "🍒")),
    ("lemon", 34**3, 40000, "Три лимона ×4", ("🍋", "🍋", "🍋")),
    ("bell", 12**3, 100000, "Три колокольчика ×10", ("🔔", "🔔", "🔔")),
    ("diamond", 6**3, 400000, "Три алмаза ×40", ("💎", "💎", "💎")),
    ("exclusive", 2**3, 1500000, "Три SCM★ ×150", ("SCM★", "SCM★", "SCM★")),
    ("jackpot", 2**3, 0, "ДЖЕКПОТ SCM", ("SCM", "SCM", "SCM")),
)
PAYTABLE = (("loss", TICKETS-sum(r[1] for r in _PAID), 0,
             "Без выплаты", ("🍋", "🍒", "🔔")),) + _PAID
_BY_ID = {r[0]:r for r in PAYTABLE}
_TRIPLES = {"🍋":"lemon", "🔔":"bell", "💎":"diamond", "SCM★":"exclusive", "SCM":"jackpot"}
assert sum(r[1] for r in PAYTABLE) == TICKETS
assert all(len(r)==REEL_SIZE and Counter(r)==SYMBOL_COUNTS for r in REELS)


def evaluate_line(symbols):
    """Highest applicable left-to-right prize; actual symbols remain in receipt."""
    if len(symbols)!=3 or any(s not in SYMBOL_COUNTS for s in symbols):
        raise ValueError("Invalid symbols")
    a,b,c=symbols
    if a=="🍒":
        kind="cherry_three" if b==c=="🍒" else "cherry_two" if b=="🍒" else "cherry_one"
    else:
        kind=_TRIPLES.get(a,"loss") if a==b==c else "loss"
    row=_BY_ID[kind]
    return (*row[:4],tuple(symbols))


def draw_spin(stops):
    """One independently chosen stop per reel creates all three visible rows."""
    if len(stops)!=3 or any(type(s) is not int or not 0<=s<REEL_SIZE for s in stops):
        raise ValueError("Invalid stops")
    return [[REELS[i][(stops[i]+offset)%REEL_SIZE] for i in range(3)]
            for offset in (-1,0,1)]


def outcome(ticket):
    """Enumerate the full 64³ equally likely centre-line outcomes for auditing."""
    if type(ticket) is not int or not 0<=ticket<TICKETS:
        raise ValueError("Invalid draw")
    stops=(ticket//4096, ticket//64%64, ticket%64)
    return evaluate_line([REELS[i][stops[i]] for i in range(3)])


def payout(stake,row,pool_cents):
    if row[0]=="jackpot":
        return (pool_cents//100)*99//100
    return stake*row[2]//10000


def base_rtp():
    return Fraction(sum(r[1]*r[2] for r in PAYTABLE),TICKETS*10000)*100


def nominal_rtp():
    # Progressive additions remain in the common pool until paid; retained 1%
    # rolls into the next jackpot. Existing pool seeds are not part of base RTP.
    return float(base_rtp()+JACKPOT_CONTRIBUTION_PERCENT)
