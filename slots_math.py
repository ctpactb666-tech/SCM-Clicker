"""Exact integer-ticket SCM Slots mathematics; no client-controlled outcomes."""
TICKETS = 1_000_000
# id, tickets, gross payout / stake in basis points. Jackpot is a separate pool.
PAYTABLE = (
    ("loss", 239950, 0, "Без выплаты", ("🍋", "🍒", "🔔")),
    ("half", 350000, 5000, "Возврат половины", ("🍒", "🍒", "🍋")),
    ("even", 250000, 10000, "Возврат ставки", ("🍒", "🍒", "🍒")),
    ("double", 120000, 20000, "Выигрыш ×2", ("🔔", "🔔", "🔔")),
    ("triple", 30000, 30000, "Выигрыш ×3", ("💎", "💎", "💎")),
    ("five", 10000, 50000, "Выигрыш ×5", ("SCM★", "SCM★", "SCM★")),
    ("jackpot", 50, 0, "ДЖЕКПОТ SCM", ("SCM", "SCM", "SCM")),
)
assert sum(row[1] for row in PAYTABLE) == TICKETS


def outcome(ticket):
    if type(ticket) is not int or not 0 <= ticket < TICKETS:
        raise ValueError("Invalid draw")
    for row in PAYTABLE:
        if ticket < row[1]:
            return row
        ticket -= row[1]
    raise AssertionError("Incomplete paytable")


def payout(stake, row, pool_cents):
    if row[0] == "jackpot":
        return (pool_cents // 100) * 99 // 100
    return stake * row[2] // 10000


def nominal_rtp():
    """Gross payouts plus every fully lost stake eventually paid as jackpot."""
    lost_percent = next(r[1] for r in PAYTABLE if r[0] == "loss") / TICKETS * 100
    return sum(r[1] * r[2] for r in PAYTABLE) / TICKETS / 100 + lost_percent

