import json
import random
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from src.cardgame import advise, market, score, strategy


def _reference_classify(cards):
    counts = Counter(card[0] for card in cards)
    values = [score.RANKS.index(card[0]) for card in cards]
    flush = len(cards) == 5 and len({card[1] for card in cards}) == 1
    straight = len(cards) == 5 and len(counts) == 5 and max(values) - min(values) == 4
    if straight and flush:
        return '族中秘闻'
    kinds = sorted(counts.values(), reverse=True)
    if kinds[0] == 4:
        return '四家族'
    if kinds == [3, 2]:
        return '三二互证'
    if flush:
        return '同族'
    if straight:
        return '连环'
    if kinds[0] == 3:
        return '三方'
    if kinds[:2] == [2, 2]:
        return '双发'
    if kinds[0] == 2:
        return '成对'
    if kinds[0] == 5:
        raise ValueError('五张相同点数未验证')
    return '散证'


class ScoreTests(unittest.TestCase):
    def test_classify_matches_count_reference_for_random_and_boundaries(self):
        rng = random.Random(71423)
        deck = [rank + suit for rank in score.RANKS for suit in 'MRSF']
        hands = [
            ['AM'], ['AM', 'AR'], ['AM', 'AR', 'AS'],
            ['AM', 'AR', 'AS', 'AF'], ['AM', 'KM', 'QM', 'JM', 'TM'],
            ['2M', '3M', '4M', '5M', '6M'], ['AM', '2M', '3M', '4M', '5M'],
            ['AM', 'AM', 'AM', 'AM', 'AM'], ['AM', 'AR', 'AS', 'AF', 'KM'],
            ['2M', '4R', '6S', '8F', 'TM', 'QM'],
        ]
        hands.extend([rng.choices(deck, k=1 + rng.randrange(12)) for _ in range(240)])
        for cards in hands:
            with self.subTest(cards=cards):
                try:
                    expected = _reference_classify(cards)
                except Exception as exc:
                    with self.assertRaises(type(exc)):
                        score.classify(cards)
                else:
                    self.assertEqual(score.classify(cards), expected)

    def test_classify_with_rules_preserves_alliance_suit_mapping(self):
        cases = [
            (['2M', '4R', '6M', '8R', 'TM'], True, False),
            (['2S', '4F', '6S', '8F', 'TS'], True, False),
            (['2X', '4X', '6X', '8X', 'TX'], True, False),
            (['2X', '4X', '6M', '8R', 'TS'], True, False),
            (['2M', '4R', '6S', '8F', 'TM'], False, True),
            (['2M', '5R', '7S', '9F', 'QM'], False, True),
        ]
        for cards, alliance, jump in cases:
            mapped = [card[0] + {'R': 'M', 'F': 'S'}.get(card[1], card[1]) for card in cards] if alliance else cards
            expected = _reference_classify(mapped)
            if jump and expected in ('三方', '双发', '成对', '散证', '同族') and len(cards) == 5:
                values = sorted(score.RANKS.index(card[0]) for card in cards)
                if len(set(values)) == 5 and all(1 <= b - a <= 2 for a, b in zip(values, values[1:])):
                    expected = '族中秘闻' if expected == '同族' else '连环'
            with self.subTest(cards=cards, alliance=alliance, jump=jump):
                self.assertEqual(score.classify_with_rules(cards, alliance, jump), expected)

    def test_evaluate_matches_reference_for_random_and_boundaries(self):
        rng = random.Random(240102)
        names = '储君之冠 偶合之冠 奇巧之冠 首秀 上流阶层 加冕 金月之冠 霜雪之冠 血蔷之冠 长风之冠 穷途之冠 节俭 同谋 公信之冠 孤行之冠 稳定结构 众者之冠 双子之冠 双射之冠 孪生之冠 默契之冠 二进之冠 同乐之冠 镜中之冠 血亲之冠 亲与爱 顺与从 流淌之冠 承继之冠 最后一战 饱和集 弃子之冠 互斥集 奇数至上 偶数至上 安可 群像 跳跃'.split()
        deck = [rank + suit for rank in score.RANKS for suit in 'MRSF']
        hands = [
            ['AM'], ['AM', 'AR'], ['AM', 'KM', 'QM', 'JM', '9M'],
            ['AM', 'AR', 'AS', 'AF', 'KM'], ['2M', '4R', '6S', '8F', 'TM'],
            ['AM', 'AM', 'AM', 'AM', 'AM'], ['2X', '4X', '6X', '8X', 'TX'],
        ]
        hands.extend([rng.choices(deck, k=1 + rng.randrange(12)) for _ in range(160)])
        base_names = list(score.BASE)
        for index, cards in enumerate(hands):
            knowers = [
                dict(id=rng.choice(('named', 'alliance', 'radiate')), name=name,
                     blue=rng.randrange(-3, 4), red=rng.randrange(-2, 3),
                     mult=rng.choice((1, 1.5, 2)), joy=rng.choice((1, 1.25)))
                for name in rng.choices(names, k=rng.randrange(7))
            ]
            levels = {
                name: [score.BASE[name][0] + rng.randrange(3) * 10, score.BASE[name][1] + rng.randrange(3)]
                for name in rng.sample(base_names, rng.randrange(5))
            }
            state = dict(knowers=knowers, levels=levels, enhanced=bool(rng.randrange(2)),
                         offline_eval=bool(rng.randrange(2)), moon_feather=bool(rng.randrange(2)),
                         last_play=bool(rng.randrange(2)))
            joy = tuple(rng.choices(cards, k=rng.randrange(min(3, len(cards)) + 1)))
            discards = rng.randrange(5)
            with self.subTest(index=index, cards=cards):
                try:
                    expected = advise._evaluate_reference(cards, state, joy, discards)
                except Exception as exc:
                    with self.assertRaises(type(exc)):
                        advise.evaluate(cards, state, joy, discards)
                else:
                    self.assertEqual(advise.evaluate(cards, state, joy, discards), expected)

    def test_evaluate_cache_tracks_in_place_state_changes(self):
        cards = ['QS', '9M', '8R', '7F', '6M']
        state = dict(knowers=[dict(id='named', name='上流阶层', blue=2)], levels={})
        first = advise.evaluate(cards, state)
        state['knowers'][0]['blue'] += 1
        second = advise.evaluate(cards, state)
        self.assertNotEqual(first, second)
        self.assertEqual(second, advise._evaluate_reference(cards, state))

    def test_recorded_hands(self):
        levels = {'双发': (60, 4)}
        cases = [
            ('AM KM QM JM 9M', (), 600),
            ('AR KR QR JR 10R', (), 1510),
            ('AM AR KM KR', ('pair', 'moon'), 4050),
            ('AM AR KM KR', ('moon', 'pair'), 4860),
            ('10M 3M JR KS 8S', ('moon', 'pair'), 330),
            ('JF 10F 9F 8R 7M', ('moon', 'pair'), 2142),
        ]
        for hand, order, expected in cases:
            with self.subTest(hand=hand, order=order):
                result = score.evaluate(score.parse(hand), order, levels)
                self.assertEqual(result['分数'], expected)

    def test_best_hand_search(self):
        best = score.solve('AM KM QM JM 10M 9M 8M 7M')[0]
        self.assertEqual(best['分数'], 1510)
        self.assertEqual(score.solve('AM KM QM JM 10M 9M 8M 7M', reorder=False)[0]['从上到下'], [])

    def test_parse_normalizes_and_rejects_invalid_hands(self):
        self.assertEqual(score.parse('10m ar KM'), ['TM', 'AR', 'KM'])
        for hand in ('', 'AM XX', 'AM KM 2M 3M 4M 5M 6M 7M 8M 9M TM JM QM'):
            with self.subTest(hand=hand), self.assertRaises(ValueError):
                score.parse(hand)


class AdviseStateTests(unittest.TestCase):
    def test_defaults_are_pure_and_independent(self):
        with mock.patch('builtins.open', side_effect=AssertionError('unexpected state read')):
            first = advise.load_state()
        self.assertEqual(first, advise.DEFAULT_STATE)
        first['levels']['双发'] = [60, 4]
        first['knowers'].append({'id': 'x', 'name': 'x'})
        self.assertEqual(advise.load_state(), advise.DEFAULT_STATE)
        self.assertEqual(advise.DEFAULT_STATE['slots'], 6)
        self.assertEqual(advise.DEFAULT_STATE['max_plays'], 3)

    def test_explicit_load_merges_defaults_and_save_round_trips(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config' / 'state.json'
            path.parent.mkdir()
            path.write_text(json.dumps({
                'levels': {'双发': [60, 4]},
                'knowers': [{'id': 'named', 'name': '加冕'}],
                'slots': 4,
            }, ensure_ascii=False), encoding='utf-8-sig')
            loaded = advise.load_state(path)
            self.assertEqual(loaded['levels'], {'双发': [60, 4]})
            self.assertEqual(loaded['knowers'], [{'id': 'named', 'name': '加冕'}])
            self.assertEqual(loaded['slots'], 4)
            self.assertEqual(loaded['max_disc'], 3)
            self.assertEqual(loaded['targets'], {})
            loaded['played'] = {'散证': 10}
            loaded['no_face'] = True
            advise.save_state(loaded, path)
            self.assertEqual(advise.load_state(str(path)), loaded)
            self.assertEqual(advise.load_state(Path(tmp) / 'missing.json'), advise.DEFAULT_STATE)
        with self.assertRaises(ValueError):
            advise.save_state({}, None)


class StrategyTests(unittest.TestCase):
    def setUp(self):
        self.state = dict(knowers=[dict(id='double', name='双射之冠', red=16)],
                          levels={}, plays=2, disc=0, seen=[])

    def test_take_guaranteed_win(self):
        cards = 'AS 9M 8M AM JM 7M 3R 9R'.split()
        action, _, choice = strategy.plan(cards, self.state, 2090)
        self.assertEqual(action, 'play')
        self.assertEqual(choice['分数'], 2090)

    def test_stage_four(self):
        self.state.update(cur_round="3/14", knowers=[], disc=2, plays=4)
        desc = "若打出的传闻只有2张参与计分+15可信度"
        offers = [dict(t=name, cx=x, cy=y) for name, x, y in [
            ("二进之冠", 1186, 309), ("溢流", 646, 531), ("升格", 1186, 531)]]
        # The offer's description must confirm the name line before it is buyable.
        offers.append(dict(t=desc, cx=1200, cy=350))
        rows = market.offers(self.state, offers)
        self.assertEqual([r[1] for r in rows], ["二进之冠"])
        cards = "AR AF KM KR QM 6S 5R 5F".split()
        self.assertEqual(strategy.plan(cards, self.state, 1100)[0], "discard")
        self.state["knowers"].append(rows[0][-1])
        self.assertEqual(strategy.plan(cards, self.state, 1100)[2]["分数"], 884)

    def test_offer_is_bought_as_the_name_confirmed_by_its_description(self):
        self.state.update(cur_round="3/14", knowers=[], disc=2, plays=4)
        title = dict(t="双射之冠", cx=1186, cy=309)
        confirmed = market.offers(self.state, [
            title,
            dict(t="打出的传闻包含成对类型+8可信度", cx=1200, cy=350),
        ])
        self.assertEqual([r[1] for r in confirmed], ["双子之冠"])
        self.assertEqual(confirmed[0][-1]["name"], "双子之冠")
        for description in ([], [dict(t="秘密线索数量加倍，最高20", cx=1200, cy=350)]):
            with self.subTest(description=description):
                self.assertEqual(market.offers(self.state, [title, *description]), [])

    def test_round_seven_modifier_order(self):
        self.state['knowers'] = [dict(id='named', name=n) for n in ('上流阶层', '加冕', '饱和集', '首秀')]
        self.state['knowers'][2]['red'] = 4
        self.state['knowers'][3]['joy'] = 1.5
        self.assertEqual(advise.evaluate(['QS'], self.state)['分数'], 900)

    def test_lager_at_full_capacity(self):
        self.state.update(cur_round='7/14', slots=1, played={'散证': 10})
        rows = market.offers(self.state, [dict(t='孤独拉格', cx=646, cy=309),
                                          dict(t='提升散证等级', cx=646, cy=365)])
        self.assertEqual(rows[0][1], '孤独拉格')
        self.assertIsNone(rows[0][-1])

    def test_last_discard(self):
        self.state.update(plays=1, disc=1)
        cards = 'AS AM AR 9M 9R 7M 3R 2F'.split()
        action, drop, _ = strategy.plan(cards, self.state, 50000)
        self.assertEqual(action, 'discard')
        self.assertTrue(1 <= len(drop) <= 5)
        self.assertTrue(set(drop) <= set(range(1, 9)))

    def test_draw_is_deterministic_and_ignores_global_random_state(self):
        import random
        state = dict(knowers=[], levels={}, plays=2, disc=2, seen=[])
        cards = 'AS AM AR 9M 9R 7M 3R 2F'.split()
        expected = strategy.draw(cards, state, 1000, 400)
        random.seed(1)
        self.assertEqual(strategy.draw(cards, state, 1000, 400), expected)
        random.seed(2)
        self.assertEqual(strategy.draw(cards, state, 1000, 400), expected)
        self.assertEqual(expected, strategy.draw(list(cards), dict(state), 1000, 400))


if __name__ == '__main__':
    unittest.main()
