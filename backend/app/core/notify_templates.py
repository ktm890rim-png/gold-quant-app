"""Chinese plain-text templates; no sending, I/O, or third-party dependencies.

Each event function accepts a payload mapping (or None) and returns (title,
body). Use ``notify(event_type, *render(event_type, payload))`` with notify.py.
Missing/None/empty values and invalid/non-finite numbers display as ``—``.
Prices and money use two decimals, PnL always includes a sign, and percentages
use one decimal. All percentage inputs are percentage points: 50 means 50.0%,
not 0.5. Currency is deliberately not assumed. Volumes are in lots.

Common trade keys match notify.format_trade_event: symbol, side, ticket (or
order_id), volume (or lots), entry_price (or open_price), exit_price (or
close_price), sl, tp, pnl (or profit), reason, timestamp. Event-specific keys
are documented on their functions. Unknown event types return a generic pair.
"""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

__all__ = [
    'order_opened', 'order_closed', 'partial_tp', 'breakeven_moved',
    'risk_halt', 'daily_loss_warning', 'gateway_disconnected',
    'gateway_reconnected', 'ai_council_veto', 'strategy_auto_paused',
    'hunter_recommendation', 'daily_report_ready', 'render',
]

_MISSING = '—'


def _get(payload, *keys):
    if isinstance(payload, Mapping):
        for key in keys:
            value = payload.get(key)
            if value is not None and value != '':
                return value
    return None


def _text(value):
    return _MISSING if value is None or value == '' else str(value)


def _number(value, *, signed=False, percent=False, lots=False):
    if value is None or isinstance(value, bool):
        return _MISSING
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            return _MISSING
        # Avoid displaying negative zero for a flat PnL.
        if signed and number.quantize(Decimal('0.01')) == 0:
            number = abs(number)
        if lots:
            return format(number, 'f')
        result = format(number, ('+' if signed else '') + ('.1f' if percent else '.2f'))
        return result + ('%' if percent else '')
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return _MISSING


def _field(payload, label, *keys, numeric=False, **format_options):
    value = _get(payload, *keys)
    return label + '：' + (_number(value, **format_options) if numeric else _text(value))


def _trade(payload):
    side = _get(payload, 'side')
    side = {'buy': '做多', 'long': '做多', 'sell': '做空', 'short': '做空'}.get(
        str(side).lower(), _text(side))
    return [
        _field(payload, '品种', 'symbol'),
        '方向：' + side,
        _field(payload, '订单号', 'ticket', 'order_id'),
    ]


def order_opened(payload=None):
    """Opened trade: common trade fields plus strategy."""
    return '黄金开仓通知', '\n'.join(_trade(payload) + [
        _field(payload, '手数', 'volume', 'lots', numeric=True, lots=True),
        _field(payload, '开仓价', 'entry_price', 'open_price', numeric=True),
        _field(payload, '止损', 'sl', numeric=True),
        _field(payload, '止盈', 'tp', numeric=True),
        _field(payload, '策略', 'strategy', 'strategy_name'),
    ])


def order_closed(payload=None):
    """Closed trade: common fields, pnl_percent in percentage points."""
    return '黄金平仓通知', '\n'.join(_trade(payload) + [
        _field(payload, '开仓价', 'entry_price', 'open_price', numeric=True),
        _field(payload, '平仓价', 'exit_price', 'close_price', numeric=True),
        _field(payload, '盈亏', 'pnl', 'profit', numeric=True, signed=True),
        _field(payload, '收益率', 'pnl_percent', numeric=True, percent=True),
        _field(payload, '原因', 'reason'),
    ])


def partial_tp(payload=None):
    """Partial take profit: closed_volume, remaining_volume, price, pnl."""
    return '分批止盈通知', '\n'.join(_trade(payload) + [
        _field(payload, '平仓手数', 'closed_volume', 'volume', numeric=True, lots=True),
        _field(payload, '剩余手数', 'remaining_volume', numeric=True, lots=True),
        _field(payload, '成交价', 'price', 'exit_price', numeric=True),
        _field(payload, '已实现盈亏', 'pnl', 'profit', numeric=True, signed=True),
    ])


def breakeven_moved(payload=None):
    """Breakeven stop adjustment: entry_price, old_sl, new_sl (or sl)."""
    return '止损已移至保本位', '\n'.join(_trade(payload) + [
        _field(payload, '开仓价', 'entry_price', 'open_price', numeric=True),
        _field(payload, '原止损', 'old_sl', numeric=True),
        _field(payload, '新止损', 'new_sl', 'sl', numeric=True),
    ])


def risk_halt(payload=None):
    """Risk halt: reason, daily_loss and daily_loss_limit (money)."""
    return '风控熔断通知', '\n'.join([
        _field(payload, '原因', 'reason'),
        _field(payload, '当日亏损', 'daily_loss', numeric=True),
        _field(payload, '当日亏损限额', 'daily_loss_limit', 'loss_limit', numeric=True),
    ])


def daily_loss_warning(payload=None):
    """Loss warning: threshold=50 or 80, daily_loss, daily_loss_limit.

    threshold (alias threshold_percent) is the reached fraction of the loss
    limit in percentage points; the caller decides when to emit each warning.
    """
    threshold = _number(_get(payload, 'threshold', 'threshold_percent'), percent=True)
    return '当日亏损预警（' + threshold + '）', '\n'.join([
        '已达亏损限额比例：' + threshold,
        _field(payload, '当日亏损', 'daily_loss', numeric=True),
        _field(payload, '当日亏损限额', 'daily_loss_limit', 'loss_limit', numeric=True),
    ])


def gateway_disconnected(payload=None):
    """Gateway disconnection: gateway, reason, timestamp."""
    return '交易网关已断开', '\n'.join([
        _field(payload, '网关', 'gateway'),
        _field(payload, '原因', 'reason'),
        _field(payload, '时间', 'timestamp'),
    ])


def gateway_reconnected(payload=None):
    """Gateway reconnection: gateway, downtime_seconds, timestamp."""
    return '交易网关已重连', '\n'.join([
        _field(payload, '网关', 'gateway'),
        _field(payload, '断线时长（秒）', 'downtime_seconds', numeric=True),
        _field(payload, '时间', 'timestamp'),
    ])


def ai_council_veto(payload=None):
    """Council veto: symbol, agent, reason, confidence in percentage points."""
    return 'AI 议会否决交易', '\n'.join([
        _field(payload, '品种', 'symbol'),
        _field(payload, '否决智能体', 'agent', 'veto_agent'),
        _field(payload, '原因', 'reason'),
        _field(payload, '置信度', 'confidence', numeric=True, percent=True),
    ])


def strategy_auto_paused(payload=None):
    """Strategy pause: strategy, reason, max_drawdown in percentage points."""
    return '策略已自动暂停', '\n'.join([
        _field(payload, '策略', 'strategy', 'strategy_name'),
        _field(payload, '原因', 'reason'),
        _field(payload, '最大回撤', 'max_drawdown', numeric=True, percent=True),
    ])


def hunter_recommendation(payload=None):
    """Hunter advice: strategy, recommendation, reason, source_url."""
    return '策略猎手新建议', '\n'.join([
        _field(payload, '策略', 'strategy', 'strategy_name'),
        _field(payload, '建议', 'recommendation'),
        _field(payload, '理由', 'reason'),
        _field(payload, '来源', 'source_url', 'source'),
        '采用或淘汰策略请由用户确认。',
    ])


def daily_report_ready(payload=None):
    """Daily report: report_date, trade_count, total_pnl, win_rate, report_path."""
    return '每日交易报告已生成', '\n'.join([
        _field(payload, '日期', 'report_date', 'date'),
        _field(payload, '交易笔数', 'trade_count'),
        _field(payload, '当日盈亏', 'total_pnl', 'pnl', numeric=True, signed=True),
        _field(payload, '胜率', 'win_rate', numeric=True, percent=True),
        _field(payload, '报告位置', 'report_path', 'report_url'),
    ])


_TEMPLATES = {name: globals()[name] for name in __all__ if name != 'render'}


def render(event_type, payload=None):
    """Dispatch by event name; missing fields and unknown names are harmless.

    Non-mapping payloads are treated as empty payloads. No notification is sent.
    """
    template = _TEMPLATES.get(event_type) if isinstance(event_type, str) else None
    if template is None:
        return '交易事件通知', '事件类型：' + _text(event_type) + '\n详情：' + _MISSING
    return template(payload)
