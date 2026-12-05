"""Offline gateway regressions: python3 mt5-gateway/test_gateway_safety.py.

All terminal operations use in-memory fakes; no terminal is initialized.
"""
import importlib.util
import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


executor = load("order_executor")
connector = load("mt5_connector")
gateway = load("run_gateway")
streamer = load("tick_streamer")


class Terminal:
    def __init__(self):
        self.sent = []
        self.tick = SimpleNamespace(bid=2000., ask=2000.30)
        self.info = SimpleNamespace(point=.01, filling_mode=3)
        self.position = SimpleNamespace(ticket=42, symbol="XAUUSD", magic=123,
                                        type=0, volume=.01, sl=1990., tp=2010.)

    def symbol_info(self, symbol):
        return self.info

    def symbol_info_tick(self, symbol):
        return self.tick

    def positions_get(self, **kwargs):
        return (self.position,)

    def order_send(self, request):
        self.sent.append(dict(request))
        return SimpleNamespace(retcode=10009, order=42)


class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"GOLDQUANT_LIVE": "1",
                              "GOLDQUANT_MASTER_LIVE_ENABLED": "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.mt5 = Terminal()

    def ex(self, **kwargs):
        return executor.GoldOrderExecutor(mt5=self.mt5, **kwargs)

    def test_master_off_blocks_all_live_paths(self):
        ex = self.ex(dry_run=False)
        os.environ["GOLDQUANT_MASTER_LIVE_ENABLED"] = "0"
        results = [ex.send_market_order("buy", .01, 1990, 2010, 123),
                   ex.modify_position({"ticket": 42, "sl": 1995, "magic": 123}),
                   ex.close_position(vars(self.mt5.position))]
        self.assertTrue(all(not result["ok"] for result in results))
        self.assertEqual(self.mt5.sent, [])

    def test_cap_cannot_be_raised_or_mutated(self):
        ex = self.ex(hard_max_lot=1)
        self.assertFalse(ex.send_market_order("buy", .04, 1990)["ok"])
        ex.hard_max_lot = 1
        self.assertFalse(ex.send_market_order("buy", .04, 1990)["ok"])

    def test_nonfinite_order_values_rejected(self):
        ex = self.ex()
        for value in (float("nan"), float("inf"), -float("inf")):
            for kwargs in ({"lot": value}, {"sl": value}, {"tp": value}, {"price": value}):
                args = {"lot": .01, "sl": 1990., "tp": 2010.}
                args.update(kwargs)
                self.assertFalse(ex.send_market_order("buy", **args)["ok"], args)

    def test_live_requires_valid_quote_and_point(self):
        ex = self.ex(dry_run=False)
        for tick in (None, SimpleNamespace(bid=float("nan"), ask=2000.),
                     SimpleNamespace(bid=2001., ask=2000.),
                     SimpleNamespace(bid=0., ask=.3)):
            self.mt5.tick = tick
            self.assertFalse(ex.send_market_order("buy", .01, 1990)["ok"])
        self.mt5.tick = SimpleNamespace(bid=2000., ask=2000.3)
        self.mt5.info.point = float("nan")
        self.assertFalse(ex.send_market_order("buy", .01, 1990)["ok"])
        self.assertEqual(self.mt5.sent, [])

    def test_transport_exception_is_not_retried(self):
        def uncertain(request):
            self.mt5.sent.append(request)
            raise RuntimeError("response lost after execution")
        self.mt5.order_send = uncertain
        result = self.ex(dry_run=False).send_market_order("buy", .01, 1990)
        self.assertFalse(result["ok"])
        self.assertEqual(len(self.mt5.sent), 1)

    def test_invalid_fill_fallback_rechecks_master(self):
        def unsupported(request):
            self.mt5.sent.append(dict(request))
            os.environ["GOLDQUANT_MASTER_LIVE_ENABLED"] = "0"
            return SimpleNamespace(retcode=10030)
        self.mt5.order_send = unsupported
        self.assertFalse(self.ex(dry_run=False).send_market_order("buy", .01, 1990)["ok"])
        self.assertEqual(len(self.mt5.sent), 1)

    def test_valid_live_fake_order_preserves_magic_and_stop(self):
        result = self.ex(dry_run=False).send_market_order("buy", .03, 1990, 2010, 9876)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.mt5.sent[0]["magic"], 9876)
        self.assertEqual(self.mt5.sent[0]["sl"], 1990)

    def test_netting_account_cannot_merge_strategy_positions(self):
        self.mt5.account_info = lambda: SimpleNamespace(margin_mode=0)
        result = self.ex(dry_run=False).send_market_order("buy", .01, 1990, magic=9876)
        self.assertFalse(result["ok"])
        self.assertEqual(self.mt5.sent, [])

    def test_live_quote_overrides_stale_price_hint(self):
        result = self.ex(dry_run=False).send_market_order("buy", .01, 1990, price=2005)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.mt5.sent[0]["price"], 2000.30)

    def test_live_modify_preserves_tp(self):
        result = self.ex(dry_run=False).modify_position({"ticket": 42, "sl": 1995, "magic": 123})
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.mt5.sent[0]["tp"], 2010)

    def test_live_modify_rejects_stop_on_wrong_side(self):
        result = self.ex(dry_run=False).modify_position({"ticket": 42, "sl": 2005, "magic": 123})
        self.assertFalse(result["ok"])
        self.assertEqual(self.mt5.sent, [])

    def test_live_close_verified_buy_reduces_position(self):
        result = self.ex(dry_run=False).close_position(vars(self.mt5.position))
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.mt5.sent[0]["position"], 42)
        self.assertEqual(self.mt5.sent[0]["type"], 1)

    def test_close_mt5_buy_type_uses_sell(self):
        result = self.ex().close_position(vars(self.mt5.position))
        self.assertTrue(result["ok"])
        self.assertEqual(result["request"]["type"], 1)
        self.assertEqual(result["request"]["magic"], 123)

    def test_modify_invalid_stop_returns_rejection(self):
        for sl in ("garbage", "-1", float("nan"), float("inf")):
            self.assertFalse(self.ex().modify_position({"ticket": 42, "sl": sl})["ok"])

    def test_live_management_rejects_other_magic(self):
        ex = self.ex(dry_run=False)
        self.assertFalse(ex.modify_position({"ticket": 42, "sl": 1995, "magic": 999})["ok"])
        position = dict(vars(self.mt5.position), magic=999)
        self.assertFalse(ex.close_position(position)["ok"])
        self.assertEqual(self.mt5.sent, [])

    def test_management_rechecks_gate_after_position_lookup(self):
        def revoke(**kwargs):
            os.environ["GOLDQUANT_MASTER_LIVE_ENABLED"] = "0"
            return (self.mt5.position,)
        self.mt5.positions_get = revoke
        ex = self.ex(dry_run=False)
        self.assertFalse(ex.modify_position({"ticket": 42, "sl": 1995, "magic": 123})["ok"])
        os.environ["GOLDQUANT_MASTER_LIVE_ENABLED"] = "1"
        self.assertFalse(ex.close_position(vars(self.mt5.position))["ok"])
        self.assertEqual(self.mt5.sent, [])

    def test_disconnected_terminal_cannot_use_cached_account_as_heartbeat(self):
        self.mt5.terminal_info = lambda: SimpleNamespace(connected=False)
        self.mt5.account_info = lambda: SimpleNamespace(login=123)
        conn = connector.MT5Connector(mt5_module=self.mt5)
        conn.connected = True
        self.assertFalse(conn.heartbeat())
        self.assertFalse(conn.connected)

    def test_failed_login_never_becomes_connected(self):
        self.mt5.initialize = lambda **kwargs: True
        self.mt5.login = lambda *args, **kwargs: False
        self.mt5.account_info = lambda: SimpleNamespace(login=999)
        conn = connector.MT5Connector(login=123, mt5_module=self.mt5)
        self.assertFalse(conn.connect())
        self.assertFalse(conn.connected)

    def test_login_exception_is_not_success(self):
        self.mt5.initialize = lambda **kwargs: True
        def fail(*args, **kwargs):
            raise RuntimeError("authentication failed")
        self.mt5.login = fail
        conn = connector.MT5Connector(login=123, mt5_module=self.mt5)
        self.assertFalse(conn.connect())

    def test_explicit_account_must_match_authenticated_account(self):
        self.mt5.initialize = lambda **kwargs: True
        self.mt5.login = lambda *args, **kwargs: True
        self.mt5.account_info = lambda: SimpleNamespace(login=999, server="broker")
        conn = connector.MT5Connector(login=123, server="broker", mt5_module=self.mt5)
        self.assertFalse(conn.connect())

    def test_adapter_preserves_panic_close_api(self):
        adapter = gateway.ExecutorAdapter(self.ex())
        results = adapter.panic_close_all([vars(self.mt5.position)])
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["ok"])

    def test_default_streamer_stays_synthetic_with_live_env(self):
        stream = streamer.TickStreamer(mt5_module=self.mt5)
        self.assertTrue(stream.is_stub)

    def test_live_runner_refuses_synthetic_market_data(self):
        runner = gateway.GatewayRunner()
        runner.live = True
        runner.connector = SimpleNamespace(get_bars=lambda *args, **kwargs: None)
        runner.streamer = streamer.TickStreamer(dry_run=True)
        runner.streamer.seed_history()
        runner._fetch_bars_via_mt5 = lambda: None
        self.assertIsNone(runner.fetch_bars())

    def test_live_runner_refuses_synthetic_tick_fallback(self):
        runner = gateway.GatewayRunner()
        runner.live = True
        runner.connector = SimpleNamespace(get_tick=lambda *args: None)
        runner.streamer = SimpleNamespace(is_stub=True, get_tick=lambda *args: {"bid": 2000})
        self.assertIsNone(runner.fetch_tick())

    def test_stub_executor_rejects_nonfinite_and_negative_values(self):
        ex = gateway.DryRunExecutor()
        for lot, sl in ((float("nan"), 1990), (-.01, 1990), (.01, -1), (.01, float("nan"))):
            self.assertFalse(ex.send_market_order("buy", lot, sl, None, 123)["ok"])

    def test_connector_spread_uses_symbol_point(self):
        self.mt5.info.point = .001
        conn = connector.MT5Connector(mt5_module=self.mt5)
        conn.connected = True
        self.assertAlmostEqual(conn.get_tick()["spread_points"], 300.)

    def test_reconnect_backoff_is_bounded(self):
        waits = []
        self.mt5.initialize = lambda **kwargs: False
        conn = connector.MT5Connector(mt5_module=self.mt5, _sleep=waits.append,
                    reconnect_max_attempts=4, reconnect_base_delay_s=2,
                    reconnect_max_delay_s=3)
        self.assertFalse(conn.reconnect())
        self.assertEqual(waits, [2, 3, 3])

    def test_websocket_event_replay_ends_after_source_exhaustion(self):
        async def replay():
            stream = streamer.TickStreamer(source=[{"time": 1700000000, "price": 2000}],
                                           history_bars=1, poll_interval=0)
            return [event async for event in stream.stream_events()]
        events = asyncio.run(asyncio.wait_for(replay(), timeout=.2))
        self.assertEqual([event["type"] for event in events], ["tick"])


if __name__ == "__main__":
    unittest.main()
