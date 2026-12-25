import unittest
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D

from tests.test_signal import ANCHOR, bar, history, mirror, sweep


def target_bar(offset=1):
    return bar(offset, '2302.50', '2308.50', '2301.50', '2307.75')


def scenario(anchor, *fills):
    return [replace(b, time=b.time + (anchor - ANCHOR)) for b in history() + [sweep(), *fills]]


def top_tier_stop():
    return bar(1, '2301.76', '2304', '2300', '2302')


class ReplayTests(unittest.TestCase):
    def test_all_in_highest_tier_is_capped_at_one_percent_at_actual_open(self):
        from forexlab.replay import replay

        trade, = replay(history() + [sweep(), top_tier_stop()]).trades
        self.assertEqual((trade.lots, trade.initial_risk_usd, -trade.net_usd),
                         (D('0.52'), D('99.32'), D('99.32')))
        self.assertEqual(trade.tier_fraction, D('0.01'))
        self.assertEqual(trade.net_planned_reward_risk, D('5.84') / D('1.91'))
        self.assertLessEqual(trade.initial_risk_usd, D('100'))
        self.assertGreater(trade.initial_risk_usd + D('1.91'), D('100'))

    def test_vetoed_entry_does_not_rearm_the_hour(self):
        from forexlab.replay import replay

        opening_on_boundary = bar(1, '2301.75', '2304', '2301', '2302.25')
        result = replay(history() + [sweep(), opening_on_boundary, sweep(2), target_bar(3)])
        self.assertEqual(len(result.signals), 1)
        self.assertEqual(result.trades, [])
        self.assertEqual(result.events[-1].reason, 'entry_outside_prior_range')

    def test_subminimum_size_skips_gold_entry(self):
        from forexlab.replay import replay

        result = replay(history() + [sweep(), target_bar()], equity=D('100'))
        self.assertEqual(result.trades, [])
        self.assertEqual(result.events[-1].reason, 'minimum_lot_exceeds_risk_budget')

    def test_remaining_daily_budget_reduces_size_and_can_veto_minimum_lot(self):
        from forexlab.replay import replay

        quiet = bar(1, '2301.76', '2304', '2301', '2302')
        gap = bar(2, '2299', '2301', '2298', '2300')
        result = replay(scenario(ANCHOR, quiet, gap)
                        + scenario(ANCHOR.replace(hour=11), top_tier_stop())
                        + scenario(ANCHOR.replace(hour=15), top_tier_stop()))
        first, second = result.trades
        self.assertEqual(first.net_usd, D('-164.32'))
        self.assertEqual((second.entry_budget_usd, second.lots, second.initial_risk_usd),
                         (D('35.68'), D('0.18'), D('34.38')))
        self.assertEqual(result.events[-1].reason, 'minimum_lot_exceeds_risk_budget')
        day = result.risk_days[ANCHOR.date()]
        self.assertEqual((day.starting_equity, day.limit, day.loss_used, day.remaining),
                         (D('10000'), D('200'), D('198.70'), D('1.30')))

    def test_same_day_win_does_not_refill_loss_budget_for_next_entry(self):
        from forexlab.replay import replay

        quiet = bar(1, '2301.76', '2304', '2301', '2302')
        gap = bar(2, '2299', '2301', '2298', '2300')
        winner = bar(1, '2301.76', '2309', '2301', '2308')
        result = replay(scenario(ANCHOR, quiet, gap)
                        + scenario(ANCHOR.replace(hour=11), winner)
                        + scenario(ANCHOR.replace(hour=15), top_tier_stop()))
        self.assertGreater(result.trades[1].net_usd, 0)
        second, third = result.entry_risk[1:]
        self.assertGreater(third.equity_usd, second.equity_usd)
        self.assertEqual(third.budget_limiter, 'daily_remaining')
        self.assertEqual((third.daily_loss_used_usd, third.entry_budget_usd, third.proposed_risk_usd),
                         (D('164.32'), D('35.68'), D('34.38')))

    def test_cost_can_downgrade_tier_or_skip_without_relaxing_gross_filter(self):
        from forexlab.replay import replay

        bars = scenario(ANCHOR, bar(1, '2303.35', '2309', '2303', '2308'))
        baseline, = replay(bars).trades
        stressed = replay(bars, cost=D('0.80'))
        self.assertEqual(baseline.tier_fraction, D('0.00125'))
        self.assertEqual(stressed.trades, [])
        decision, = stressed.entry_risk
        self.assertEqual(decision.reason, 'net_planned_reward_risk_below_1')
        self.assertEqual(decision.net_planned_reward_risk, D('3.85') / D('3.90'))
        self.assertEqual(decision.tier_fraction, D('0'))
        below_gross = scenario(ANCHOR, bar(1, '2303.36', '2309', '2303', '2308'))
        self.assertEqual(replay(below_gross).events[-1].reason, 'gross_reward_risk_below_1_5')

    def test_gap_halts_today_but_resets_to_carried_equity_next_processed_day(self):
        from forexlab.replay import replay
        from forexlab.report import replay_report

        quiet = bar(1, '2301.76', '2304', '2301', '2302')
        gap = bar(2, '2297', '2301', '2296', '2300')
        later = ANCHOR + timedelta(days=8)
        result = replay(scenario(ANCHOR, quiet, gap)
                        + scenario(ANCHOR.replace(hour=11), top_tier_stop())
                        + scenario(later, top_tier_stop()))
        self.assertEqual([d.reason for d in result.entry_risk],
                         ['next_open', 'daily_loss_budget_exhausted', 'next_open'])
        self.assertEqual([t.net_usd for t in result.trades], [D('-268.32'), D('-95.50')])
        # The same-day skip is latched despite many remaining slots, with no rows for empty days.
        first, reset = replay_report(result, 'synthetic_demo')['risk']['utc_days']
        self.assertEqual((first['utc_date'], first['loss_used_usd'], first['available_usd'], first['state']),
                         (ANCHOR.date(), D('268.32'), D('0'), 'daily_loss_budget_exhausted'))
        self.assertEqual((reset['utc_date'], reset['starting_equity_usd'], reset['loss_limit_usd']),
                         (later.date(), D('9731.68'), D('194.6336')))

    def test_eof_pending_signal_has_no_assumed_fill_or_reserve(self):
        from forexlab.replay import replay
        from forexlab.report import replay_report

        report = replay_report(replay(history() + [sweep()]), 'synthetic_demo')
        self.assertEqual(report['execution']['state'], 'waiting_for_next_open')
        self.assertEqual(report['trades'], [])
        self.assertEqual(report['risk']['entry_decisions'], [])
        self.assertEqual(report['risk']['utc_days'][-1]['open_reserved_usd'], D('0'))

    def test_report_keeps_touch_reason_after_failed_reclaim(self):
        from forexlab.replay import replay

        bad_close = bar(0, '2303.25', '2304.25', '2300.75', '2301.95')
        result = replay(history() + [bad_close, sweep(1)])
        self.assertEqual(result.signals, [])
        outcome, = [e for e in result.events if e.state == 'touch']
        self.assertEqual((outcome.reason, outcome.side), ('reclaim_not_met', 'long'))

    def test_setup_is_reported_when_last_bar_closes_exactly_at_anchor(self):
        from forexlab.replay import replay

        result = replay(history())
        decision = result.events[-1]
        self.assertEqual((decision.time, decision.state, decision.prior_high), (ANCHOR, 'armed', D('2308.00')))
        self.assertEqual(result.signals, [])

    def test_gold_short_replays_next_open_with_cost_and_rounded_risk(self):
        from forexlab.replay import replay

        result = replay(list(map(mirror, history() + [sweep(), target_bar()])))
        trade, = result.trades
        self.assertEqual((trade.signal.side, trade.signal.stop, trade.signal.target),
                         ('short', D('2307.75'), D('2300.00')))
        self.assertEqual((trade.entry_time, trade.entry, trade.exit, trade.reason),
                         (ANCHOR + timedelta(minutes=5), D('2305.50'), D('2300'), 'target'))
        self.assertEqual((trade.lots, trade.initial_risk_usd, trade.net_usd, result.equity),
                         (D('0.09'), D('23.85'), D('45.90'), D('10045.90')))

    def test_stop_wins_if_both_levels_hit_inside_entry_bar(self):
        from forexlab.replay import replay

        trade, = replay(history() + [sweep(), bar(1, '2302.50', '2309', '2299', '2305')]).trades
        self.assertEqual((trade.reason, trade.exit, trade.net_r), ('stop', D('2300.25'), -1))

    def test_standing_levels_win_at_time_exit_open(self):
        from forexlab.replay import replay

        quiet = [bar(i, '2302.50', '2306', '2301', '2304') for i in range(1, 13)]
        for opening, expected, reason in [('2299.00', '2299.00', 'gap_stop'),
                                           ('2309.00', '2308.00', 'gap_target'),
                                           ('2303.00', '2303.00', 'time_exit')]:
            with self.subTest(reason=reason):
                after = bar(13, opening, '2310', '2298', '2304')
                trade, = replay(history() + [sweep()] + quiet + [after]).trades
                self.assertEqual((trade.exit_bar_open, trade.reason, trade.exit),
                                 (after.time, reason, D(expected)))
                if reason == 'gap_stop':
                    self.assertLess(trade.net_r, -1)

    def test_missing_bar_with_open_position_freezes_replay(self):
        from forexlab.replay import replay
        from forexlab.report import replay_report

        entry = bar(1, '2302.50', '2304', '2301', '2303')
        result = replay(history() + [sweep(), entry, target_bar(3)])
        self.assertEqual(result.trades, [])
        self.assertEqual(result.unresolved.entry_time, entry.time)
        self.assertEqual(result.events[-1].reason, 'missing_bar_with_open_position')
        self.assertEqual(result.equity, D('10000'))
        self.assertEqual(result.as_of, entry.time + timedelta(minutes=5))
        day, = replay_report(result, 'synthetic_demo')['risk']['utc_days']
        self.assertEqual((day['open_reserved_usd'], day['available_usd'], day['state']),
                         (D('23.85'), D('176.15'), 'outcome_unknown'))

    def test_unavailable_flat_bar_disarms_even_if_later_candle_qualifies(self):
        from forexlab.replay import replay

        for bars in (history() + [sweep(1), target_bar(2)],
                     history() + [bar(0, 'NaN', '2305', '2301', '2304'), sweep(1), target_bar(2)]):
            with self.subTest(bars=len(bars)):
                result = replay(bars)
                self.assertEqual(result.signals, [])
                self.assertIn(result.events[-1].reason, ('missing_bar', 'invalid_bar'))
