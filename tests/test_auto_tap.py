"""SCM Clicker: permanent energy-free auto tap with UTC daily count cap."""
from datetime import datetime, timedelta
import unittest
from auto_tap import settle


class AutoTapTests(unittest.TestCase):
    def simulate(self, seconds, **changes):
        start=datetime(2026, 11, 3, 10)
        data=dict(start=start, end=start+timedelta(seconds=seconds),
                  energy=10, maximum=10, energy_at=start, interval=60,
                  rate=1, base_reward=.5, tap_limit=1000)
        data.update(changes)
        return settle(**data)

    def test_autotaps_never_consume_main_energy_even_after_long_offline(self):
        r=self.simulate(60, energy=0, tap_limit=100)
        self.assertEqual((r['taps'],r['gain'],r['energy']),(60,30,1))
        r=self.simulate(60, energy=10, tap_limit=100)
        self.assertEqual((r['taps'],r['gain'],r['energy']),(60,30,10))

    def test_daily_count_stops_at_limit_without_extra_awards(self):
        r=self.simulate(50000, energy=1, tap_limit=30)
        self.assertEqual((r['taps'],r['taps_today'],r['gain'],r['energy']),(30,30,15,10))
        r=self.simulate(1000, tap_limit=0)
        self.assertEqual(r['taps'],1000)  # engine accepts no cap; admin enforces >=1

    def test_cap_rolls_over_at_midnight_utc_not_on_app_reopen(self):
        start=datetime(2026,11,3,23,59,58)
        r=self.simulate(5,start=start,end=start+timedelta(seconds=5),energy_at=start,tap_limit=2)
        self.assertEqual((r['taps'],r['taps_today'],r['gain']),(3,2,1.5))
        self.assertEqual(r['earned_date'],'2026-11-04')

    def test_daily_e_cap_and_count_cap_are_independent(self):
        r=self.simulate(50,base_reward=.5,cap=1,tap_limit=100)
        self.assertEqual((r['taps'],r['taps_today'],r['gain']),(2,2,1))
        r=self.simulate(50,base_reward=.5,cap=0,tap_limit=7)
        self.assertEqual((r['taps'],r['taps_today'],r['gain']),(7,7,3.5))

    def test_special_bonuses_respect_exact_activation_windows(self):
        start=datetime(2026,11,3,10)
        r=self.simulate(10,boosts=[(start+timedelta(seconds=3),start+timedelta(seconds=7))])
        self.assertEqual(r['gain'],7)
        r=self.simulate(10,multiplier=2,multiplier_until=start+timedelta(seconds=5))
        self.assertEqual(r['gain'],7)

    def test_partial_polls_no_duplicate_auto_income(self):
        reference=self.simulate(120)
        start=datetime(2026,11,3,10)
        args=dict(start=start,energy=10,maximum=10,energy_at=start,
                  interval=60,rate=1,base_reward=.5,tap_limit=1000)
        taps=gain=0
        for step in range(1,1201):
            r=settle(**args,end=start+timedelta(seconds=step/10))
            taps+=r['taps'];gain+=r['gain']
            args.update(start=r['settled_at'],energy=r['energy'],
                        energy_at=r['energy_at'],earned_date=r['earned_date'],
                        earned_today=r['earned_today'],taps_today=r['taps_today'])
        self.assertEqual((taps,gain,r['energy']),(reference['taps'],reference['gain'],reference['energy']))

    def test_permanent_purchase_stays_capped_and_energy_free_for_ten_days(self):
        r=self.simulate(11*86400, energy=0, tap_limit=50)
        self.assertEqual(r['taps'],12*50)
        self.assertEqual(r['gain'],12*25)
        self.assertEqual(r['energy'],10)


if __name__=='__main__':
    unittest.main()
