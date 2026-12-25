from datetime import date
from decimal import Decimal as D
from unittest import TestCase

from forexlab.risk import DailyRisk, risk_fraction


class RiskPolicyTests(TestCase):
    def test_net_reward_risk_tier_boundaries_and_per_trade_cap(self):
        cases = {'0.99': '0', '1': '0.00125', '1.49': '0.00125', '1.5': '0.0025',
                 '2': '0.005', '2.5': '0.0075', '3': '0.01', '100': '0.01'}
        for reward_risk, expected in cases.items():
            with self.subTest(reward_risk=reward_risk):
                self.assertEqual(risk_fraction(D(reward_risk)), D(expected))

    def test_daily_budget_uses_base_equity_and_wins_do_not_refill(self):
        day = DailyRisk(date(2025, 1, 11), D('10000'))
        day.record(D('-190'))
        day.record(D('300'))
        self.assertEqual(day.limit, D('200'))
        self.assertEqual(day.loss_used, D('190'))
        self.assertEqual(day.budget(D('10110'), D('3')), D('10'))

    def test_open_reserve_reduces_remaining_budget(self):
        day = DailyRisk(date(2025, 1, 11), D('10000'))
        day.record(D('-160'))
        self.assertEqual(day.budget(D('9840'), D('3'), reserved=D('30')), D('10'))
        self.assertEqual(day.budget(D('9840'), D('3'), reserved=D('50')), D('0'))

    def test_loss_beyond_cap_blocks_until_next_utc_day(self):
        day = DailyRisk(date(2025, 1, 11), D('10000'))
        day.record(D('-250'))
        self.assertEqual(day.budget(D('9750'), D('3')), D('0'))
        self.assertIs(day.roll(date(2025, 1, 11), D('9750')), day)
        next_day = day.roll(date(2025, 1, 12), D('9750'))
        self.assertEqual(next_day.limit, D('195'))
        self.assertEqual(next_day.loss_used, D('0'))
        self.assertEqual(next_day.budget(D('9750'), D('3')), D('97.50'))

    def test_insolvent_equity_does_not_enable_sizing(self):
        day = DailyRisk(date(2025, 1, 11), D('10000'))
        self.assertEqual(day.budget(D('-10'), D('3')), D('0'))

    def test_rejects_invalid_or_backward_risk_state(self):
        day = DailyRisk(date(2025, 1, 11), D('10000'))
        with self.assertRaises(ValueError):
            day.roll(date(2025, 1, 10), D('10000'))
        with self.assertRaises(ValueError):
            day.record(D('NaN'))
        with self.assertRaises(ValueError):
            day.budget(D('10000'), D('3'), reserved=D('-1'))
