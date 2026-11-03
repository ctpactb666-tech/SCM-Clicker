"""Offline tap simulation must match frequent online settlement exactly."""
from datetime import datetime,timedelta
import unittest
from auto_tap import settle


class AutoTapTests(unittest.TestCase):
    def simulate(self,seconds,**changes):
        self.start=datetime(2026,11,3,10)
        data=dict(start=self.start,end=self.start+timedelta(seconds=seconds),
            energy=10,maximum=10,energy_at=self.start,interval=60,rate=1,base_reward=.5)
        data.update(changes)
        return settle(**data)

    def test_energy_exhausts_then_resumes_only_after_refill(self):
        r=self.simulate(60)
        self.assertEqual((r['taps'],r['gain'],r['energy']),(10,5,0))
        r=self.simulate(61)
        self.assertEqual((r['taps'],r['gain'],r['energy']),(11,5.5,0))

    def test_empty_energy_allows_one_tap_per_minute_offline(self):
        r=self.simulate(3600,energy=0)
        self.assertEqual((r['taps'],r['gain'],r['energy']),(60,30,0))

    def test_rate_comes_from_levels_and_can_never_overdraw_energy(self):
        r=self.simulate(2,rate=3)
        self.assertEqual((r['taps'],r['gain'],r['energy']),(6,3,4))
        r=self.simulate(10,rate=100)
        self.assertEqual((r['taps'],r['gain'],r['energy']),(10,5,0))

    def test_bonus_only_applies_during_the_actual_activation_window(self):
        start=datetime(2026,11,3,10)
        r=self.simulate(10,boosts=[(start+timedelta(seconds=3),start+timedelta(seconds=7))])
        self.assertEqual(r['gain'],7)
        r=self.simulate(10,multiplier=2,multiplier_until=start+timedelta(seconds=5))
        self.assertEqual(r['gain'],7)

    def test_cap_pauses_spending_and_rolls_over_at_midnight(self):
        r=self.simulate(10,cap=1)
        self.assertEqual((r['taps'],r['gain'],r['energy']),(2,1,8))
        start=datetime(2026,11,3,23,59,58)
        r=self.simulate(4,start=start,end=start+timedelta(seconds=4),energy_at=start,cap=.5)
        self.assertEqual((r['taps'],r['gain']),(2,1))

    def test_reopening_and_subsecond_polling_never_restart_or_duplicate_taps(self):
        reference=self.simulate(120)
        start=self.start
        args=dict(start=start,energy=10,maximum=10,energy_at=start,interval=60,rate=1,base_reward=.5)
        taps=gain=0
        for step in range(1,1201):
            r=settle(**args,end=start+timedelta(seconds=step/10))
            taps+=r['taps'];gain+=r['gain']
            args.update(start=r['settled_at'],energy=r['energy'],energy_at=r['energy_at'],
                        earned_date=r['earned_date'],earned_today=r['earned_today'])
        self.assertEqual((taps,gain,r['energy']),(reference['taps'],reference['gain'],reference['energy']))

    def test_permanent_purchase_keeps_working_after_ten_days(self):
        r=self.simulate(11*86400,energy=0)
        self.assertEqual(r['taps'],11*1440)
        self.assertEqual(r['gain'],11*720)
