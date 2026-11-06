"""Independent hand fixtures, betting rules, side pots and conservation simulations."""
import copy
import random
import unittest
from collections import Counter
import poker_engine as g


def room(stacks=(1000, 1000), now=1000, small=25, big=50):
    r = g.fresh_room(small, big)
    for i, stack in enumerate(stacks):
        r['seats'][i] = {'uid': i + 10, 'name': 'Игрок ' + str(i), 'stack': stack, 'seen': now}
    return r


def deck(seed=1):
    cards = [r + s for s in g.SUITS for r in g.RANKS]
    random.Random(seed).shuffle(cards)
    return cards


class Ranking(unittest.TestCase):
    def test_categories_and_wheel(self):
        cases = [('As Ks Qs Js Ts 2d 3c', (8, 14)), ('Ac Ad Ah As 2s 3s 4s', (7, 14, 4)),
            ('Ac Ad Ah Ks Kd 2c 3c', (6, 14, 13)), ('Ac Jc 9c 5c 3c Ks Qh', (5, 14, 11, 9, 5, 3)),
            ('Ac 2d 3h 4s 5c Kd Qs', (4, 5)), ('9c Td Jh Qs Kd 2c 3c', (4, 13)),
            ('Ac Ad Ah 3s 5c Kd Qs', (3, 14, 13, 12)), ('Ac Ad Kh Ks Qh 2d 3c', (2, 14, 13, 12)),
            ('Ac Ad Kh Qs Jh 2d 3c', (1, 14, 13, 12, 11)), ('Ac Kd Jh 9s 7h 2d 3c', (0, 14, 13, 11, 9, 7))]
        for cards, expected in cases:
            with self.subTest(cards=cards): self.assertEqual(g.best_hand(cards.split()), expected)

    def test_two_trips_make_full_house_and_three_pairs_use_kicker(self):
        self.assertEqual(g.best_hand('As Ah Ad Ks Kh Kc 2d'.split()), (6, 14, 13))
        self.assertEqual(g.best_hand('As Ah Ks Kh Qc Qd Jd'.split()), (2, 14, 13, 12))

    def test_board_tie_and_suit_has_no_rank(self):
        a = g.best_hand('As Ks Qs Js Ts 2d 3d'.split())
        b = g.best_hand('As Ks Qs Js Ts 4h 5h'.split())
        self.assertEqual(a, b)
        self.assertGreater(g.best_hand('As Ah Kd Qd Jd 3c 2c'.split()), g.best_hand('Ac Ad Ks Qc Tc 3h 2h'.split()))

    def test_bad_cards(self):
        for cards in ['As As 3c 4c 5c', 'Xs 2c 3c 4c 5c', 'As Ks']:
            with self.assertRaises(ValueError): g.best_hand(cards.split())


class CombinationHints(unittest.TestCase):
    def test_preflop_pair_and_high_card(self):
        self.assertEqual(g.current_combination(['As','Ah'])['rank'],1)
        self.assertFalse(g.current_combination(['As','Ah'])['complete'])
        self.assertEqual(g.current_combination(['As','Kh'])['name'],'Старшая карта')

    def test_best_five_is_exactly_the_settlement_score(self):
        cards='Ah Kh Qh Jh Th 2c 3d'.split(); hint=g.current_combination(cards)
        self.assertEqual(hint['name'],'Роял-флеш');self.assertEqual(len(hint['cards']),5)
        self.assertEqual(g.best_hand(hint['cards']),g.best_hand(cards))
        self.assertEqual(hint['available'],cards)

    def test_board_combination_and_partial_two_pairs(self):
        self.assertEqual(g.current_combination('As Ad Ks Kd'.split())['rank'],2)
        self.assertEqual(g.current_combination('2c 3d As Ks Qs Js Ts'.split())['rank'],8)


class Betting(unittest.TestCase):
    def test_heads_up_button_is_small_and_acts_first(self):
        r = room(); g.deal(r, 1000, deck())
        h = r['hand']; self.assertEqual(r['button'], 0)
        self.assertEqual(h['small_seat'], 0); self.assertEqual(h['big_seat'], 1)
        self.assertEqual(h['turn'], 0); self.assertEqual(h['bets'][:2], [25, 50])
        g.act(r, 0, 'call', None, 1001)
        self.assertEqual(r['hand']['turn'], 1)
        g.act(r, 1, 'check', None, 1002)
        self.assertEqual(r['hand']['stage'], 'flop'); self.assertEqual(r['hand']['turn'], 1)
        self.assertEqual(len(r['hand']['board']), 3)

    def test_nine_players_cards_unique_big_blind_option(self):
        r = room((1000,) * 9); g.deal(r, 1000, deck())
        h = r['hand']; self.assertEqual(h['turn'], 3)
        self.assertEqual(len(set(c for pair in h['hole'].values() for c in pair)), 18)
        for i in [3, 4, 5, 6, 7, 8, 0, 1]: g.act(r, i, 'call', None, 1001)
        self.assertEqual(r['hand']['turn'], 2)
        g.act(r, 2, 'check', None, 1002); self.assertEqual(r['hand']['stage'], 'flop')

    def test_raises_short_allin_does_not_reopen(self):
        r = room((1000, 125, 1000)); g.deal(r, 1000, deck())
        g.act(r, 0, 'raise', 100, 1001)
        g.act(r, 1, 'allin', None, 1002)
        self.assertEqual(r['hand']['current'], 125)
        g.act(r, 2, 'call', None, 1003)
        self.assertFalse(g.legal(r, 0)['can_raise'])
        with self.assertRaises(ValueError): g.act(r, 0, 'raise', 200, 1004)
        g.act(r, 0, 'call', None, 1004)
        self.assertEqual(r['hand']['stage'], 'flop')

    def test_full_raise_reopens(self):
        r = room((1000,) * 3); g.deal(r, 1000, deck())
        g.act(r, 0, 'raise', 100, 1001); g.act(r, 1, 'raise', 150, 1002)
        g.act(r, 2, 'call', None, 1003)
        self.assertTrue(g.legal(r, 0)['can_raise']); self.assertEqual(g.legal(r, 0)['min_to'], 200)

    def test_illegal_move_does_not_mutate(self):
        r = room(); g.deal(r, 1000, deck()); before = copy.deepcopy(r)
        for i, action, amount in [(1, 'fold', None), (0, 'check', None), (0, 'raise', 70), (0, 'raise', True), (0, 'raise', 999999)]:
            with self.assertRaises(ValueError): g.act(r, i, action, amount, 1001)
            self.assertEqual(r, before)

    def test_allin_runout_and_conservation(self):
        r = room((25, 50)); g.deal(r, 1000, deck())
        self.assertIsNone(r['hand']); self.assertEqual(len(r['last_result']['board']), 5)
        self.assertEqual(sum(p['stack'] for p in r['seats'] if p), 75)

    def test_short_stack_must_answer_allin(self):
        r = room((1000, 100)); g.deal(r, 1000, deck())
        g.act(r, 0, 'allin', None, 1001)
        self.assertIsNotNone(r['hand']); self.assertEqual(r['hand']['turn'], 1)
        g.act(r, 1, 'call', None, 1002)
        self.assertIsNone(r['hand']); self.assertEqual(sum(p['stack'] for p in r['seats'] if p), 1100)
        self.assertEqual(sum(x['amount'] for x in r['last_result']['pots']), 200)

    def test_fold_and_uncalled_raise_refund(self):
        r = room(); g.deal(r, 1000, deck())
        g.act(r, 0, 'raise', 500, 1001); g.act(r, 1, 'fold', None, 1002)
        self.assertIsNone(r['hand']); self.assertEqual(r['seats'][0]['stack'], 1050)
        self.assertEqual(r['seats'][1]['stack'], 950)
        self.assertEqual(r['last_result']['revealed'], {})
        self.assertEqual(r['last_result']['pot'], 100)
        self.assertEqual(r['last_result']['awards'][0]['amount'], 100)
        self.assertEqual(r['last_result']['refunds'][0]['amount'], 450)

    def test_side_pots_and_split_odd_chip(self):
        r = room((0, 0, 0)); h = {'id': 1, 'players': [0, 1, 2], 'folded': [],
            'hole': {'0': ['As', 'Ah'], '1': ['Ks', 'Kh'], '2': ['Qs', 'Qh']},
            'board': ['2c', '4d', '7s', '8h', '9d'], 'names': {'0':'A','1':'B','2':'C'},
            'total': [100, 200, 300] + [0] * 6}
        r['hand'] = h; g.finish(r, 1000, True)
        self.assertEqual([p['stack'] for p in r['seats'] if p], [300, 200, 100])
        r = room((0, 0, 0)); r['button'] = 0
        r['hand'] = {**h, 'folded': [2], 'hole': {'0': ['2d','3d'], '1':['4h','5h'], '2':['6c','7c']},
                    'board':['As','Ks','Qs','Js','Ts'], 'total':[5,5,5]+[0]*6}
        g.finish(r, 1000, True)
        self.assertEqual([p['stack'] for p in r['seats'] if p], [7, 8, 0])

    def test_timeout_and_departure_do_not_reset_opponent_timer(self):
        r = room((1000,) * 3); g.deal(r, 1000, deck())
        deadline = r['hand']['deadline']; g.fold_leaver(r, 1, 1005)
        self.assertEqual(r['hand']['deadline'], deadline)
        g.tick(r, deadline)
        self.assertIsNone(r['hand'])
        self.assertEqual(r['last_result']['awards'][0]['seat'], 2)

    def test_allin_player_leaving_keeps_showdown_eligibility(self):
        r = room((100,1000,1000));g.deal(r,1000,deck())
        g.act(r,0,'allin',None,1001)
        g.fold_leaver(r,0,1002)
        self.assertNotIn(0,r['hand']['folded'])
        self.assertEqual(r['hand']['turn'],1)
        self.assertEqual(sum(p['stack'] for p in r['seats'] if p)+sum(r['hand']['total']),2100)

    def test_departed_raiser_cannot_force_lone_opponent_to_call_dead_bet(self):
        r=room((1000,1000,100));g.deal(r,1000,deck())
        g.act(r,0,'raise',200,1001);g.act(r,1,'call',None,1002);g.act(r,2,'call',None,1003)
        self.assertEqual(r['hand']['stage'],'flop')
        g.act(r,1,'raise',100,1004);g.act(r,0,'raise',200,1005)
        g.fold_leaver(r,0,1006)
        self.assertIsNone(r['hand'])
        self.assertEqual(sum(p['stack'] for p in r['seats'] if p),2100)
        self.assertEqual(r['last_result']['pot'],700)
        self.assertEqual(r['last_result']['refunds'],[{'seat':0,'amount':100}])

    def test_last_non_allin_player_wins_abandoned_side_pot(self):
        r=room((700,800,900));r['hand']={'id':1,'players':[0,1,2],
            'folded':[0,1],'total':[300,200,100]+[0]*6,'board':[],
            'names':{'0':'A','1':'B','2':'C'}}
        g.finish(r,1000,False)
        self.assertEqual([p['stack'] for p in r['seats'] if p],[800,800,1400])
        self.assertEqual(r['last_result']['pot'],500)
        self.assertEqual(r['last_result']['awards'],[{'seat':2,'name':'C','amount':500,'combination':'Без вскрытия'}])

    def test_timeout_check_when_free_and_no_auto_wager(self):
        r = room(); g.deal(r, 1000, deck());g.act(r, 0, 'call', None, 1001)
        g.tick(r, 1032)
        self.assertEqual(r['hand']['stage'], 'flop')
        self.assertEqual(sum(r['hand']['total']), 100)

    def test_waiting_midhand_player_not_dealt_and_inactive_not_redealt(self):
        r = room(); g.deal(r, 1000, deck())
        r['seats'][5] = {'uid': 55, 'name': 'Late', 'stack': 1000, 'seen': 1000}
        self.assertNotIn(5, r['hand']['players'])
        g.act(r, 0, 'fold', None, 1001)
        self.assertFalse(g.deal(r, 1002))
        self.assertFalse(g.deal(r, 1100))

    def test_ten_second_pause_allows_late_players_into_next_hand(self):
        r = room();g.deal(r, 1000, deck(11))
        g.act(r, 0, 'fold', None, 1001)
        self.assertIsNone(r['hand'])
        self.assertEqual(r['next_deal'], 1011)
        r['seats'][5] = {'uid': 55, 'name': 'Новый игрок', 'stack': 1000, 'seen': 1005}
        self.assertFalse(g.deal(r, 1010.999, deck(12)))
        self.assertTrue(g.deal(r, 1011, deck(12)))
        self.assertIn(5, r['hand']['players'])

    def test_royal_flush_name_matches_comparison_rank(self):
        royal = g.current_combination('As Ks Qs Js Ts 2d 3c'.split())
        straight_flush = g.current_combination('9c 8c 7c 6c 5c 2d 3h'.split())
        self.assertEqual(royal['name'], 'Роял-флеш')
        self.assertEqual(straight_flush['name'], 'Стрит-флеш')
        self.assertEqual(royal['rank'], straight_flush['rank'])
        self.assertGreater(tuple(royal['score']), tuple(straight_flush['score']))

    def test_random_3000_hands_conserve_every_chip(self):
        rng = random.Random(38)
        for n in range(3000):
            stacks = [rng.randint(1, 3000) for _ in range(rng.randint(2, 9))]
            r = room(stacks); g.deal(r, 1000, deck(n))
            actions = 0
            while r['hand']:
                h = r['hand']; i = h['turn']; options = g.legal(r, i)
                action = rng.choice(['fold', 'check' if options['check'] else 'call', 'allin'] if options['can_raise'] else ['fold', 'check' if options['check'] else 'call'])
                g.act(r, i, action, None, 1001 + actions)
                self.assertEqual(sum(p['stack'] for p in r['seats'] if p) + (sum(r['hand']['total']) if r['hand'] else 0), sum(stacks))
                self.assertTrue(all(p['stack'] >= 0 for p in r['seats'] if p))
                actions += 1; self.assertLess(actions, 160)
            self.assertEqual(sum(p['stack'] for p in r['seats'] if p), sum(stacks))


if __name__ == '__main__': unittest.main()
