"""Game integration without loading the bank HTTP/credit service."""
import json


def rule(db, game, source, Settings):
    raw = db.query(Settings.value).filter_by(key='scm_bank_terms_v1').scalar()
    policy = json.loads(raw).get('games', {}).get(game, {}).get(source, {'bps': 0, 'minimum': 0}) if raw else {'bps': 0, 'minimum': 0}
    if game == 'slots' and source == 'jackpot':
        # Always charge the configured commission on any positive jackpot win,
        # regardless of an old threshold saved in the database.
        return {'bps': policy['bps'], 'minimum': 0}
    return policy


def calculate(policy, gross):
    return gross * policy['bps'] // 10000 if gross >= policy['minimum'] else 0


def fee(db, game, source, gross, Settings):
    return calculate(rule(db, game, source, Settings), gross)


def poker_post(db, amount, table_id, hand_id, seat, uid):
    from models import BankTotals, BankLedger
    from bank_ledger import post
    post(db.connection(), BankTotals, BankLedger, amount * 100, 'poker_fee',
         f'poker:{table_id}:{hand_id}:{seat}', uid)
