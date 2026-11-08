"""Monthly SCM E Bank credit invariants; no production wallet or scheduler required."""
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from types import SimpleNamespace
from bank_finance import (monthly_annuity, advance_months, anchored_monthly_due, next_loan_due,
                          amount_due_now, serialize, overdue_days)
from bank import encode


class BankMonthlyLoanTests(unittest.TestCase):
    def test_31st_monthly_anniversary_uses_real_calendar(self):
        approved=datetime(2026,1,31,14,30)
        self.assertEqual(advance_months(approved,1),datetime(2026,2,28,14,30))
        self.assertEqual(advance_months(approved,2),datetime(2026,3,31,14,30))
        leap=datetime(2028,1,31,8)
        self.assertEqual(advance_months(leap,1),datetime(2028,2,29,8))

    def test_bank_local_approval_date_is_same_on_next_month(self):
        # 23:30 UTC on 7 Nov is already 8 Nov in the SCM Bot's Moscow zone.
        from config import config
        old=config.BOT_TIMEZONE
        config.BOT_TIMEZONE='Europe/Moscow'
        try:
            approved=datetime(2026,11,7,23,30)
            due=anchored_monthly_due(approved,1)
            display=due.replace(tzinfo=timezone.utc).astimezone(ZoneInfo('Europe/Moscow'))
            self.assertEqual(display.date().isoformat(),'2026-12-08')
            self.assertEqual((display.hour,display.minute),(2,30))
        finally:
            config.BOT_TIMEZONE=old

    def test_one_million_credit_interest_reduces_with_principal(self):
        rows=monthly_annuity(1_000_000,1200,12)
        self.assertEqual(len(rows),12)
        self.assertEqual(sum(row['principal'] for row in rows),1_000_000)
        self.assertEqual(sum(row['amount'] for row in rows),
                         1_000_000+sum(row['interest'] for row in rows))
        self.assertGreater(rows[0]['interest'],rows[-1]['interest'])
        self.assertTrue(all(row['amount']>0 and row['principal']>0 for row in rows))
        self.assertLessEqual(len({x['amount'] for x in rows}),2)

    def test_zero_interest_and_tiny_amounts(self):
        rows=monthly_annuity(12,0,12)
        self.assertEqual([x['amount'] for x in rows],[1]*12)
        self.assertEqual(sum(x['interest'] for x in rows),0)
        with self.assertRaises(ValueError):
            monthly_annuity(5,1000,12)

    def test_pending_plan_is_usable_before_approval(self):
        rows=monthly_annuity(1200,1200,3)
        record=SimpleNamespace(id=12,user_id=7,kind='loan',status='pending',
            principal=1200,interest=sum(r['interest'] for r in rows),
            paid=0,terms=encode({'bps':1200,'months':3,'schedule':rows,
                 'repayment_mode':'monthly_annuity'}),
            created_at=datetime(2026,11,8),due_at=None,reviewer=None)
        self.assertIsNone(next_loan_due(record)[0])
        self.assertEqual(serialize(record)['repayment_schedule'][0]['amount'],rows[0]['amount'])

    def test_due_amount_tracks_early_payments_without_double_charge(self):
        approved=datetime(2026,11,8,10,0)
        rows=monthly_annuity(1000,1200,3)
        for i,r in enumerate(rows,1):
            r['due_at']=advance_months(approved,i).isoformat()+'Z'
        record=SimpleNamespace(id=13,user_id=7,kind='loan',status='active',
            principal=1000,interest=sum(r['interest'] for r in rows),
            paid=0,terms=encode({'bps':1200,'months':3,'schedule':rows,
                'repayment_mode':'monthly_annuity'}),
            created_at=approved,due_at=advance_months(approved,3),reviewer=1)
        due1=advance_months(approved,1)
        self.assertEqual(amount_due_now(record,due1-timedelta(seconds=1)),0)
        self.assertEqual(amount_due_now(record,due1),rows[0]['amount'])
        record.paid=rows[0]['amount']
        self.assertEqual(amount_due_now(record,due1),0)
        record.paid+=rows[1]['amount']+rows[2]['amount']
        record.status='closed'
        self.assertEqual(amount_due_now(record,advance_months(approved,3)),0)
        self.assertIsNone(next_loan_due(record)[0])

    def test_progressive_monthly_delinquency(self):
        from bank_finance import overdue_penalty
        self.assertEqual([overdue_penalty(n) for n in (0,1,7,8,30,31)],
                         [0,5,5,10,10,20])

    def test_same_bank_calendar_day_payment_is_not_overdue(self):
        from config import config
        old=config.BOT_TIMEZONE
        config.BOT_TIMEZONE='Europe/Moscow'
        try:
            due=datetime(2026,12,8,10,0)
            # 20:59 UTC -> 23:59 in Moscow, still due day.
            self.assertEqual(overdue_days(due,datetime(2026,12,8,20,59)),0)
            # 21:01 UTC -> 00:01 Moscow next day.
            self.assertEqual(overdue_days(due,datetime(2026,12,8,21,1)),1)
        finally:
            config.BOT_TIMEZONE=old


if __name__=="__main__":
    unittest.main()
