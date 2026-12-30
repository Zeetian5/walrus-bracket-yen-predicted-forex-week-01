#!/usr/bin/env python3
import os
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from unittest import mock

import bot


class TrendTests(unittest.TestCase):
    def test_uptrend_long(self):
        p = [100 + i * 0.1 for i in range(100)]
        self.assertGreater(bot.trend_score(p, p), 0.05)

    def test_downtrend_short(self):
        p = [110 - i * 0.1 for i in range(100)]
        self.assertLess(bot.trend_score(p, p), -0.05)

    def test_flat_near_zero(self):
        p = [100.0] * 100
        self.assertAlmostEqual(bot.trend_score(p, p), 0.0, places=6)

    def test_short_history_zero(self):
        self.assertEqual(bot.trend_score([1, 2], [1, 2]), 0.0)

    def test_pick_strongest_pair(self):
        scores = {"USD-JPY.MASSIVE_FX": 0.2, "EUR-USD.MASSIVE_FX": -0.8}
        pair, score = bot.pick_pair(scores)
        self.assertEqual(pair[0], "EUR-USD.MASSIVE_FX")
        self.assertEqual(score, -0.8)

    def test_pick_home_when_all_weak(self):
        pair, _ = bot.pick_pair({"EUR-USD.MASSIVE_FX": 0.01})
        self.assertEqual(pair[0], "USD-JPY.MASSIVE_FX")

    def test_direction_hysteresis(self):
        self.assertEqual(bot.direction(0.01, -1), -1)
        self.assertEqual(bot.direction(-0.5, 1), -1)
        self.assertEqual(bot.direction(0.5, -1), 1)


class BracketTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 30, 16, tzinfo=timezone.utc)

    def test_bank_at_plus5(self):
        self.assertEqual(bot.bracket_action(0.05, 0, {}, self.now), "bank")

    def test_day_stop_at_minus22(self):
        self.assertEqual(bot.bracket_action(-0.022, 0, {}, self.now), "day_stop")

    def test_peak_stop(self):
        self.assertEqual(bot.bracket_action(0, -0.04, {}, self.now), "peak_stop")

    def test_paused_wins(self):
        st = {"paused_until": (self.now + timedelta(hours=2)).isoformat()}
        self.assertEqual(bot.bracket_action(0.09, 0, st, self.now), "paused")

    def test_inside_bracket_none(self):
        self.assertIsNone(bot.bracket_action(0.02, -0.01, {}, self.now))

    def test_brake_tiers(self):
        self.assertEqual(bot.gross_cap_x(0, 100), 19.9)
        self.assertEqual(bot.gross_cap_x(-0.013, 100), 15.0)
        self.assertEqual(bot.gross_cap_x(-0.019, 100), 10.0)

    def test_deadline_halve_and_margin_cap(self):
        self.assertAlmostEqual(bot.gross_cap_x(0, 5), 9.95)
        self.assertEqual(bot.gross_cap_x(0, 100, margin_cap_x=12.0), 12.0)

    def test_slice_cap_235(self):
        self.assertLessEqual(bot.SLICE_FRAC, 0.235)
        qty = bot.slice_qty(bot.SLICE_FRAC * 100000, 162.0, True)
        self.assertEqual(qty, 23500)

    def test_slice_qty_non_usd_base(self):
        qty = bot.slice_qty(23500, 1.06, False)
        self.assertAlmostEqual(qty * 1.06, 23500, delta=2)


class BotCycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, "state.json")
        patcher = mock.patch.object(bot, "STATE_PATH", self.state)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.b = bot.Bot(live=True, commit8="abcd1234", sleep=lambda s: None)

    def fake_http(self, account=None, positions=None, order_resp=None):
        account = account or {"equity": "100000", "domains": [
            {"domain": "fx", "in_session": True}]}
        positions = positions if positions is not None else {"items": []}

        def _http(method, path, body=None, auth=True, retries=4):
            if path == "/v1/account":
                return 200, account
            if path == "/v1/positions":
                return 200, positions
            if path == "/v1/orders":
                return order_resp or (201, {"order": {"status": "filled"}})
            raise AssertionError(path)
        return _http

    def run_with(self, scores, **kw):
        with mock.patch.object(bot, "http", self.fake_http(**kw)), \
                mock.patch.object(bot, "prices",
                                  side_effect=lambda slug, w: [100.0] * 50), \
                mock.patch.object(bot, "trend_score",
                                  side_effect=lambda p7, p1: scores.pop(0)):
            return self.b.run_once()

    def test_open_all_in_slices_tagged(self):
        placed = []
        orig = self.b.place
        self.b.place = lambda *a: placed.append(a) or orig(*a)
        summary = self.run_with([-0.8] + [0.0] * 5)
        # strongest is USD-JPY here (first score), short, 19.9x in slices
        self.assertEqual(summary["action"], "open")
        self.assertEqual(summary["desired"], 1990000)
        self.assertTrue(all(a[1] == "sell" for a in placed))
        self.assertTrue(all(a[2] <= 23500 for a in placed))
        self.assertEqual(self.b.state["seq"], len(placed))

    def test_bank_flattens_and_pauses(self):
        self.b.state.update(day=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                            day_anchor=100000, peak=106000)
        pos = {"items": [{"symbol": "EUR-USD.MASSIVE_FX", "qty": "-100000",
                          "market_value": "-106000"}]}
        summary = self.run_with([0.0] * 6,
                                account={"equity": "106000", "domains": [
                                    {"domain": "fx", "in_session": True}]},
                                positions=pos)
        self.assertEqual(summary["action"], "bank")
        self.assertIn("paused_until", self.b.state)
        self.assertGreater(self.b.orders_sent, 0)

    def test_wrong_side_close_first(self):
        pos = {"items": [{"symbol": "USD-JPY.MASSIVE_FX", "qty": "500000",
                          "market_value": "500000"}]}
        summary = self.run_with([-0.8] + [0.0] * 5, positions=pos)
        self.assertEqual(summary["action"], "close_first")

    def test_account_read_fail_aborts(self):
        with mock.patch.object(bot, "http", return_value=(0, None)):
            self.assertEqual(self.b.run_once(), {"error": "account_read"})
        self.assertEqual(self.b.orders_sent, 0)

    def test_out_of_session_no_orders(self):
        summary = self.run_with([0.0] * 6, account={
            "equity": "100000",
            "domains": [{"domain": "fx", "in_session": False}]})
        self.assertEqual(self.b.orders_sent, 0)
        self.assertFalse(summary["in_session"])

    def test_429_stops_cycle(self):
        summary = self.run_with([-0.8] + [0.0] * 5,
                                order_resp=(429, {"code": "rate_limited"}))
        self.assertEqual(self.b.orders_sent, 1)
        self.assertTrue(self.b.stop_cycle)

    def test_margin_refusal_caps_gross(self):
        self.run_with([-0.8] + [0.0] * 5, order_resp=(
            422, {"order": {"status": "rejected",
                            "reason": "insufficient_margin"}}))
        self.assertIn("margin_cap_x", self.b.state)
        self.assertTrue(self.b.stop_cycle)

    def test_dry_run_burns_no_seq(self):
        dry = bot.Bot(live=False, commit8="dryrun00", sleep=lambda s: None)
        dry.place("USD-JPY.MASSIVE_FX", "buy", 1000, "open")
        self.assertEqual(dry.state["seq"], 0)
        self.assertEqual(dry.orders_sent, 1)

    def test_tag_format_and_seq_persisted(self):
        tag = self.b.next_tag()
        self.assertEqual(tag, "mf1.abcd1234.1")
        self.assertEqual(bot.load_json(self.state, {})["seq"], 1)


class BindTests(unittest.TestCase):
    def test_nonce_shape(self):
        import bind
        n = bind.bind_nonce()
        self.assertRegex(n, r"^mf1:[a-z2-7]{40}$")


if __name__ == "__main__":
    unittest.main()
