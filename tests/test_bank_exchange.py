"""SCM Bank FX math never uses floats or unbounded transfer amounts."""
import unittest
from bank_exchange import DEFAULT, quote, micro_from_text, scm_text, validate_config, version


class FXMath(unittest.TestCase):
    def test_baseline_is_ten_thousand_e_and_minimum_five_percent(self):
        c=DEFAULT.copy()
        self.assertFalse(c['enabled'])
        self.assertEqual((c['rate_e'],c['buy_fee_bps'],c['sell_fee_bps']),(10000,500,500))
        q=quote(c,'buy',micro_from_text('1'))
        self.assertEqual((q['base_e'],q['fee_e'],q['e_total']),(10000,500,10500))
        q=quote(c,'sell',micro_from_text('1'))
        self.assertEqual((q['base_e'],q['fee_e'],q['e_total']),(10000,500,9500))

    def test_fractional_scm_never_rounds_down_a_purchase(self):
        q=quote(DEFAULT,'buy',micro_from_text('0.001'))
        self.assertEqual((q['base_e'],q['fee_e'],q['e_total']),(10,1,11))
        self.assertEqual((quote(DEFAULT,'sell',micro_from_text('0.001'))['e_total']),9)
        for x in ('0','0.0001','1e4','-1','0.1234','1,0',' 1',1,True):
            with self.subTest(x=x),self.assertRaises(ValueError):
                micro_from_text(x)
        self.assertEqual(scm_text(1234000),'1.234')

    def test_course_revision_and_commissions_are_strict(self):
        newer={**DEFAULT,'rate_e':12000,'buy_fee_bps':1300,'sell_fee_bps':750}
        self.assertNotEqual(version(newer),version(DEFAULT))
        self.assertEqual(quote(newer,'buy',micro_from_text('2'))['e_total'],27120)
        self.assertEqual(quote(newer,'sell',micro_from_text('2'))['e_total'],22200)
        for cfg in ({**DEFAULT,'buy_fee_bps':499}, {**DEFAULT,'sell_fee_bps':1},
                    {**DEFAULT,'rate_e':0}, {**DEFAULT,'enabled':'true'},
                    {**DEFAULT,'buy_fee_bps':10000}):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                validate_config(cfg)

    def test_very_large_orders_are_rejected_before_wallet_mutation(self):
        with self.assertRaises(ValueError):
            quote(DEFAULT,'buy',micro_from_text('900000000'))
        with self.assertRaises(ValueError):
            quote(DEFAULT,'sell',micro_from_text('999999999'))

if __name__ == '__main__':
    unittest.main()
