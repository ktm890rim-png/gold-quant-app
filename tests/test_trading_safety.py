"""Offline behavioural safety coverage; no real broker, AI or state files."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from threading import Event as ThreadEvent
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.ai.agents import AgentCouncil, COORDINATOR_KEY, ROLES
from app.core.manual_trader import ManualTrader, PendingQueue
from app.core.news_filter import Event, NewsFilter
from app.core.auto_trader import AutoTrader
from app.core.ai_auto_loop import AiAutoConfig, AiAutoLoop
from app.core.paper_account import PaperAccount
from app.core.risk_manager import RiskConfig, RiskManager


def _paper_queue():
    paper = PaperAccount(state_path=":memory:", start_balance=10000,
                         spread_price=0, cost_per_trade=0)
    risk = RiskManager()
    risk.start_day(10000)
    audit = Mock()
    trader = ManualTrader(paper, risk_manager=risk, audit=audit)
    return paper, risk, PendingQueue(trader, audit=audit)


def _signal():
    return dict(symbol="XAUUSD", action="buy", lot=0.01, price=2000,
                sl_price=1995, tp_price=2010)


def test_auto_trader_consumes_requested_lot_under_risk_caps():
    import pandas as pd

    class RequestedLotStrategy:
        magic_number = 52001
        symbol = "XAUUSD"

        def generate_signals(self, bars):
            out = bars.copy()
            out["signal"] = 0
            out["sl_price"] = float("nan")
            out["tp_price"] = float("nan")
            out["requested_lot"] = float("nan")
            out.loc[out.index[-1], ["signal", "sl_price", "tp_price",
                                    "requested_lot"]] = [1, 1990, 2010, 0.03]
            return out

    bars = pd.DataFrame({
        "time": [datetime.now(timezone.utc)],
        "open": [2000.0], "high": [2001.0], "low": [1999.0],
        "close": [2000.0], "volume": [1.0],
    })

    paper = PaperAccount(state_path=":memory:", start_balance=10000,
                         spread_price=0, cost_per_trade=0)
    capped_risk = RiskManager(RiskConfig(max_total_lot=0.02))
    capped_risk.start_day(10000)
    trader = AutoTrader({52001: RequestedLotStrategy()}, capped_risk, paper)
    assert trader.start()
    sent = trader.on_closed_bar(bars)
    assert len(sent) == 1 and sent[0]["lot"] == 0.02
    assert paper.get_positions()[0]["volume"] == 0.02

    blocked_paper = PaperAccount(state_path=":memory:", start_balance=10000,
                                 spread_price=0, cost_per_trade=0)
    risk = RiskManager()
    risk.start_day(10000)
    blocked_trader = AutoTrader({52001: RequestedLotStrategy()}, risk,
                                blocked_paper)
    assert blocked_trader.start()
    assert blocked_trader.on_closed_bar(
        bars, open_positions=[{"magic": 1, "symbol": "XAUUSD", "lot": 0.01}]
    ) == []
    assert blocked_paper.get_positions() == []
    assert "total lot" in blocked_trader.rejections[-1]["reason"]


def test_auto_trader_consumes_intended_lot_alias_and_scales_paper_cost():
    import pandas as pd

    class IntendedLotStrategy:
        magic_number = 52001
        symbol = "XAUUSD"

        def generate_signals(self, bars):
            out = bars.copy()
            out["signal"] = 0
            out["sl_price"] = float("nan")
            out["tp_price"] = float("nan")
            out["intended_lot"] = float("nan")
            out.loc[out.index[-1], ["signal", "sl_price", "tp_price",
                                    "intended_lot"]] = [1, 1990, 2010, 0.03]
            return out

    bars = pd.DataFrame({
        "time": [datetime.now(timezone.utc)],
        "open": [2000.0], "high": [2001.0], "low": [1999.0],
        "close": [2000.0], "volume": [1.0],
    })
    paper = PaperAccount(state_path=":memory:", start_balance=10000,
                         spread_price=0)
    risk = RiskManager()
    risk.start_day(10000)
    trader = AutoTrader({52001: IntendedLotStrategy()}, risk, paper)
    assert trader.start()

    sent = trader.on_closed_bar(bars)

    assert len(sent) == 1
    position = paper.get_positions()[0]
    assert position["volume"] == 0.03
    assert position["cost_per_trade"] == 0.54
    closed = paper.close_position(position["ticket"], 2001.0)
    assert closed["trade"]["profit"] == 2.46


def test_auto_trader_counts_hinted_lot_when_enforcing_combined_risk_cap():
    import pandas as pd

    class RequestedLotStrategy:
        symbol = "XAUUSD"

        def __init__(self, magic):
            self.magic_number = magic

        def generate_signals(self, bars):
            out = bars.copy()
            out["signal"] = 0
            out["sl_price"] = float("nan")
            out["tp_price"] = float("nan")
            out["requested_lot"] = float("nan")
            out.loc[out.index[-1], ["signal", "sl_price", "tp_price",
                                    "requested_lot"]] = [1, 1990, 2010, 0.02]
            return out

    bars = pd.DataFrame({
        "time": [datetime.now(timezone.utc)],
        "open": [2000.0], "high": [2001.0], "low": [1999.0],
        "close": [2000.0], "volume": [1.0],
    })
    paper = PaperAccount(state_path=":memory:", start_balance=10000,
                         spread_price=0, cost_per_trade=0)
    risk = RiskManager(RiskConfig(max_total_lot=0.03))
    risk.start_day(10000)
    trader = AutoTrader({
        52001: RequestedLotStrategy(52001),
        52002: RequestedLotStrategy(52002),
    }, risk, paper)
    assert trader.start()

    sent = trader.on_closed_bar(bars)

    assert len(sent) == 1
    assert len(paper.get_positions()) == 1
    assert "total lot" in trader.rejections[-1]["reason"]


def test_ai_auto_clamps_requested_lot_to_total_risk_cap():
    from app.core.ai_auto_loop import _analyst_module

    paper = PaperAccount(state_path=":memory:", start_balance=10000,
                         spread_price=0)
    risk = RiskManager(RiskConfig(max_total_lot=0.02))
    risk.start_day(10000)
    loop = AiAutoLoop(
        AiAutoConfig(ai_enabled=False, trading_mode_respect=False),
        risk_manager=risk, executor=paper)
    signal = {
        "strategy": "requested-size", "magic": 52001,
        "direction": 1, "entry_price": 2000.0,
        "sl_price": 1990.0, "tp_price": 2010.0,
        "requested_lot": 0.03,
    }
    decisions = []

    with patch("app.core.ai_auto_loop._analyst_module", return_value=None):
        executed = loop._process_signal(
            signal, symbol="XAUUSD", df=None, bar_dt=None, tick=None,
            last_price=2000.0, spread_points=None, open_now=[],
            bar_orders=0, sink=decisions)

    assert executed is True
    assert paper.get_positions()[0]["volume"] == 0.02


def test_ai_auto_preserves_fixed_paper_cost_without_lot_hint():
    paper = PaperAccount(state_path=":memory:", start_balance=10000,
                         spread_price=0)
    risk = RiskManager()
    risk.start_day(10000)
    loop = AiAutoLoop(
        AiAutoConfig(ai_enabled=False, trading_mode_respect=False),
        risk_manager=risk, executor=paper)
    signal = {
        "strategy": "built-in", "magic": 51001,
        "direction": 1, "entry_price": 2000.0,
        "sl_price": 1990.0, "tp_price": 2010.0,
    }

    with patch("app.core.ai_auto_loop._analyst_module", return_value=None):
        executed = loop._process_signal(
            signal, symbol="XAUUSD", df=None, bar_dt=None, tick=None,
            last_price=2000.0, spread_points=None, open_now=[],
            bar_orders=0, sink=[])

    assert executed is True
    position = paper.get_positions()[0]
    closed = paper.close_position(position["ticket"], 2001.0)
    assert closed["trade"]["cost"] == 0.36
    assert closed["trade"]["profit"] == 0.64


def test_pending_approval_executes_once_and_cannot_be_replayed():
    paper, _, queue = _paper_queue()
    pid = queue.enqueue(_signal())
    assert paper.get_positions() == []
    assert len(queue.list_pending()) == 1
    assert queue.approve(pid)["ok"] is True
    assert queue.approve(pid)["ok"] is False
    assert len(paper.get_positions()) == 1
    assert queue.get(pid)["status"] == "executed"
    assert queue.list_pending() == []


def test_pending_concurrent_approval_cannot_send_twice():
    paper, _, queue = _paper_queue()
    pid = queue.enqueue(_signal())
    entered, release = ThreadEvent(), ThreadEvent()
    original = paper.open_position

    def blocking_send(*args, **kwargs):
        entered.set()
        assert release.wait(5), "test failed to release executor"
        return original(*args, **kwargs)

    with patch.object(paper, "open_position", side_effect=blocking_send) as send:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(queue.approve, pid)
            try:
                assert entered.wait(5), "approval never reached executor"
                assert queue.approve(pid)["ok"] is False
            finally:
                release.set()
            assert first.result(timeout=5)["ok"] is True
        assert send.call_count == 1
    assert len(paper.get_positions()) == 1


def test_pending_approval_rechecks_risk_at_execution_time():
    paper, risk, queue = _paper_queue()
    pid = queue.enqueue(_signal())
    risk.panic()
    assert queue.approve(pid)["ok"] is False
    risk.reset_panic()
    assert queue.approve(pid)["ok"] is False
    assert queue.get(pid)["status"] == "execution_rejected"
    assert paper.get_positions() == []


def test_pending_rejected_and_expired_signals_never_execute():
    paper, _, queue = _paper_queue()
    pid = queue.enqueue(_signal())
    assert queue.reject(pid)["ok"] is True
    assert queue.approve(pid)["ok"] is False
    with patch("app.core.manual_trader.time.time", return_value=1000):
        expired = queue.enqueue(_signal())
    with patch("app.core.manual_trader.time.time", return_value=1121):
        assert queue.approve(expired)["ok"] is False
        assert queue.get(expired)["status"] == "expired"
    assert paper.get_positions() == []


class _CouncilProvider:
    def __init__(self, name, stance):
        self.name, self.stance, self.calls = name, stance, 0

    def is_available(self):
        return True

    def analyze(self, prompt, **kwargs):
        self.calls += 1
        return dict(stance=self.stance, confidence=1, comment="test opinion")


def test_council_risk_veto_overrides_unanimous_longs_and_skips_commander():
    long = _CouncilProvider("bull", "long")
    veto = _CouncilProvider("risk", "veto")
    commander = _CouncilProvider("commander", "long")
    env = {f"AGENT_PROVIDER_{role['env_suffix']}": "bull" for role in ROLES}
    env.update(AGENT_PROVIDER_RISK_OFFICER="risk",
               AGENT_PROVIDER_COORDINATOR="commander")
    council = AgentCouncil(providers=[long, veto, commander], env=env)
    result = council.discuss("XAUUSD", signal={"direction": "long"}, force=True)
    assert long.calls > 0 and veto.calls == 1
    assert result["veto"] is True
    assert result["decision"]["action"] == "skip"
    assert result["decision"]["decided_by"] == "veto"
    assert commander.calls == 0


def test_news_blackout_includes_both_boundaries_and_reopens_afterwards():
    moment = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc)
    for name in ("NFP", "CPI", "FOMC"):
        event = Event(name=name, time_utc=moment)
        news = NewsFilter(events=[event], currencies=["USD"])
        for offset in (-30, 0, 15):
            assert news.check(moment + timedelta(minutes=offset)) == (True, event)
        for offset in (-1801, 901):
            assert news.check(moment + timedelta(seconds=offset)) == (False, None)


def test_news_blackout_ignores_low_impact_and_unrelated_currency():
    moment = datetime(2026, 12, 4, 13, 30, tzinfo=timezone.utc)
    news = NewsFilter(events=[Event("minor", impact="low", time_utc=moment),
                              Event("EUR release", currency="EUR", time_utc=moment)],
                      currencies=["USD"])
    assert news.check(moment) == (False, None)


def test_paper_stop_trigger_closes_at_sl_once_for_both_sides():
    for direction in (1, -1):
        paper = PaperAccount(state_path=":memory:", start_balance=10000,
                             spread_price=0, cost_per_trade=0)
        sl, tp = 2000 - direction * 5, 2000 + direction * 10
        assert paper.open_position(direction, 0.01, 2000, sl=sl, tp=tp)["ok"]
        assert paper.check_sltp({"XAUUSD": 2000}) == []
        closed = paper.check_sltp({"XAUUSD": sl - direction})
        assert len(closed) == 1
        assert closed[0]["close_reason"] == "sl"
        assert closed[0]["exit_price"] == sl
        assert closed[0]["profit"] == -5
        assert paper.get_positions() == []
        assert paper.check_sltp({"XAUUSD": tp}) == []
        assert len(paper.get_trades()) == 1


def test_paper_sl_wins_if_legacy_state_has_overlapping_sl_tp():
    # A point quote cannot hit both valid SL and TP. Model a persisted legacy
    # overlap explicitly to exercise the defensive SL-first branch, not OHLC.
    for direction in (1, -1):
        paper = PaperAccount(state_path=":memory:", spread_price=0, cost_per_trade=0)
        sl = 2000 - direction * 5
        assert paper.open_position(direction, 0.01, 2000, sl=sl,
                                   tp=2000 + direction * 10)["ok"]
        paper.positions[0]["tp_price"] = sl
        closed = paper.check_sltp({"XAUUSD": sl})
        assert len(closed) == 1
        assert closed[0]["close_reason"] == "sl"
        assert closed[0]["exit_price"] == sl
