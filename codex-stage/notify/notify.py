"""Best-effort XAUUSD notifications, using only the Python standard library.

Usage::

    notify('order_opened', '黄金开仓', format_trade_event(trade))
    notify('risk_halt', '风控暂停', '达到每日亏损上限', level='critical')

Events: order_opened, order_closed, risk_halt, gateway_disconnect, daily_report.
Other event names are also accepted. Levels are descriptive strings.

Configuration is read lazily on the first notify() call and retained until
process restart. Complete TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID take priority;
otherwise NOTIFY_WEBHOOK_URL selects a generic JSON POST webhook; otherwise
NoopSender records only a fixed diagnostic through the module logger. This
module never configures logging and never logs credentials, URLs, exceptions,
or message content. Telegram credentials are read exclusively from env.

Policy: synchronous, best effort, no queue and no retries. One send attempt per
3 seconds per dispatcher/process (all levels/events share the limit). New
messages during cooldown or an in-flight send are dropped, including critical
events. Failed attempts consume the interval too. No persistence or shutdown
flush is needed. HTTP operations use a 5-second socket timeout; DNS/OS delays
may exceed it, so call from an application worker if trading latency matters.
notify() returns True on sender success (including noop), False on drop/error;
ordinary exceptions, including logging failures, never escape to trading code.
Limits are process-local; separate processes need an external shared limiter.

Webhook JSON has event_type, title, body, level string fields. Redirects are
refused to avoid forwarding credentials or trading data to another endpoint.
Run ``python3 notify.py`` for offline self-tests; no real credentials/network
are used. Custom sender objects need only a send(message_dict) method.
"""

import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request

__all__ = ['notify', 'format_trade_event', 'TelegramSender', 'WebhookSender', 'NoopSender']

_LOGGER = logging.getLogger(__name__)
_INTERVAL = 3.0
_TIMEOUT = 5.0


def _log(level, message):
    try:
        _LOGGER.log(level, message)
    except Exception:
        pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _post(url, payload):
    request = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
        headers={'Content-Type': 'application/json; charset=utf-8'}, method='POST')
    opener = urllib.request.build_opener(_NoRedirect())
    with opener.open(request, timeout=_TIMEOUT) as response:
        if not 200 <= response.status < 300:
            raise ValueError('Notification endpoint rejected request')
        # Bound response memory; Telegram responses are normally tiny.
        return response.read(65537)


class NoopSender:
    """Safe fallback; logs a fixed diagnostic, never the message contents."""

    def send(self, message):
        _log(logging.INFO, 'Notification noop: no destination configured')


class TelegramSender:
    """Telegram plain-text sender. Credentials can only come from env."""

    def __init__(self):
        self._token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
        self._chat_id = os.environ.get('TELEGRAM_CHAT_ID', '').strip()
        if not self._token or not self._chat_id:
            raise ValueError('Telegram environment configuration is incomplete')

    def send(self, message):
        text = '[{level}] {title}\n{event_type}\n{body}'.format(**message)
        # Telegram's 4096 limit counts UTF-16 units; never split a surrogate.
        text = text.encode('utf-16-le', errors='replace')[:8192].decode(
            'utf-16-le', errors='ignore')
        url = 'https://api.telegram.org/bot' + urllib.parse.quote(
            self._token, safe=':') + '/sendMessage'
        raw = _post(url, {'chat_id': self._chat_id, 'text': text})
        if len(raw) > 65536 or json.loads(raw).get('ok') is not True:
            raise ValueError('Telegram rejected notification')


class WebhookSender:
    """Generic HTTP(S) JSON POST sender; a successful 2xx is acknowledged."""

    def __init__(self, url):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            raise ValueError('Webhook URL must use HTTP or HTTPS')
        self._url = url

    def send(self, message):
        _post(self._url, message)


def _sender_from_env():
    if (os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
            and os.environ.get('TELEGRAM_CHAT_ID', '').strip()):
        return TelegramSender()
    url = os.environ.get('NOTIFY_WEBHOOK_URL', '').strip()
    return WebhookSender(url) if url else NoopSender()


class _Dispatcher:
    def __init__(self, sender, clock=time.monotonic):
        self._sender = sender
        self._clock = clock
        self._last_attempt = None
        self._lock = threading.Lock()

    def notify(self, event_type, title, body, level='info'):
        if not self._lock.acquire(blocking=False):
            return False
        try:
            now = self._clock()
            if self._last_attempt is not None and now - self._last_attempt < _INTERVAL:
                return False
            self._last_attempt = now
            message = dict(event_type=str(event_type), title=str(title),
                           body=str(body), level=str(level))
            self._sender.send(message)
            return True
        except Exception:
            _log(logging.WARNING, 'Notification failed; message dropped')
            return False
        finally:
            self._lock.release()


_dispatcher = None
_init_lock = threading.Lock()


def notify(event_type, title, body, level='info'):
    """Send best effort; return False for drops/errors without raising."""
    global _dispatcher
    try:
        if _dispatcher is None:
            if not _init_lock.acquire(blocking=False):
                return False
            try:
                if _dispatcher is None:
                    _dispatcher = _Dispatcher(_sender_from_env())
            finally:
                _init_lock.release()
        return _dispatcher.notify(event_type, title, body, level)
    except Exception:
        _log(logging.WARNING, 'Notification unavailable; message dropped')
        return False


def format_trade_event(trade: dict) -> str:
    """Format a trade as Chinese plain text; missing fields are omitted.

    Recognized fields: event_type (or event), symbol (default XAUUSD), side
    (buy/sell/long/short), ticket (or order_id), volume (or lots), entry_price
    (or open_price), exit_price (or close_price), sl, tp, profit (or pnl),
    reason, timestamp. Prices/volume/currency are preserved without guessing
    units or converting timezones; zero values remain visible.
    """
    event = trade.get('event_type', trade.get('event', 'trade'))
    names = {'order_opened': '开仓', 'order_closed': '平仓',
             'risk_halt': '风控暂停', 'gateway_disconnect': '交易网关断线',
             'daily_report': '每日交易报告', 'trade': '交易事件'}
    side = str(trade.get('side', '')).lower()
    sides = {'buy': '做多', 'long': '做多', 'sell': '做空', 'short': '做空'}
    lines = [str(names.get(event, event)), '品种：' + str(trade.get('symbol') or 'XAUUSD')]
    if side:
        lines.append('方向：' + sides.get(side, side))
    fields = [('订单号', ('ticket', 'order_id')), ('手数', ('volume', 'lots')),
              ('开仓价', ('entry_price', 'open_price')),
              ('平仓价', ('exit_price', 'close_price')), ('止损', ('sl',)),
              ('止盈', ('tp',)), ('盈亏', ('profit', 'pnl')),
              ('原因', ('reason',)), ('时间', ('timestamp',))]
    for label, keys in fields:
        for key in keys:
            value = trade.get(key)
            if value is not None and value != '':
                lines.append(label + '：' + str(value))
                break
    return '\n'.join(lines)


def _self_test():
    """Offline tests: never use real environment credentials or a network."""
    import unittest
    from unittest.mock import patch

    class FakeSender:
        def __init__(self):
            self.messages = []

        def send(self, message):
            self.messages.append(message)

    class Tests(unittest.TestCase):
        def setUp(self):
            self.now = 100.0
            self.sender = FakeSender()
            self.dispatcher = _Dispatcher(self.sender, clock=lambda: self.now)

        def test_rate_limit_drops_without_queue(self):
            self.assertTrue(self.dispatcher.notify('order_opened', '开仓', '黄金'))
            self.now += 2.999
            self.assertFalse(self.dispatcher.notify('risk_halt', '停止', '风险'))
            self.now += 0.001
            self.assertTrue(self.dispatcher.notify('order_closed', '平仓', '完成'))
            self.assertEqual(len(self.sender.messages), 2)

        def test_sender_failure_is_contained_and_rate_limited(self):
            def broken(message):
                raise RuntimeError('secret must never appear in logs')
            self.sender.send = broken
            with self.assertLogs(_LOGGER, level='WARNING') as logs:
                self.assertFalse(self.dispatcher.notify('risk_halt', '停止', '风险'))
            self.assertNotIn('secret', '\n'.join(logs.output))
            self.assertFalse(self.dispatcher.notify('daily_report', '日报', '统计'))

        def test_reentrant_call_is_dropped(self):
            nested = []
            self.sender.send = lambda message: nested.append(
                self.dispatcher.notify('daily_report', '日报', '统计'))
            self.assertTrue(self.dispatcher.notify('gateway_disconnect', '断线', '网关'))
            self.assertEqual(nested, [False])

        def test_noop_environment_and_public_api(self):
            with patch.dict(os.environ, {}, clear=True), patch.dict(
                    globals(), {'_dispatcher': None}):
                self.assertIsInstance(_sender_from_env(), NoopSender)
                self.assertTrue(notify('daily_report', '日报', '统计'))
                self.assertFalse(notify('daily_report', '日报', '统计'))

        def test_selection_and_partial_telegram_config(self):
            with patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN': 'offline-test'}, clear=True):
                self.assertIsInstance(_sender_from_env(), NoopSender)
                os.environ['NOTIFY_WEBHOOK_URL'] = 'http://localhost/fake'
                self.assertIsInstance(_sender_from_env(), WebhookSender)
                os.environ['TELEGRAM_CHAT_ID'] = '123'
                self.assertIsInstance(_sender_from_env(), TelegramSender)

        def test_chinese_trade_format_preserves_zero(self):
            body = format_trade_event({'event_type': 'order_closed', 'side': 'buy',
                                       'volume': 0.1, 'entry_price': 2650,
                                       'exit_price': 2651, 'profit': 0, 'ticket': 42})
            for text in ('平仓', 'XAUUSD', '做多', '手数：0.1', '盈亏：0', '订单号：42'):
                self.assertIn(text, body)
            self.assertIn('XAUUSD', format_trade_event({}))

        def test_bad_input_does_not_escape_public_api(self):
            class BadText:
                def __str__(self):
                    raise ValueError('bad input')
            with patch.dict(globals(), {'_dispatcher': self.dispatcher}), \
                    self.assertLogs(_LOGGER, level='WARNING'):
                self.assertFalse(notify('order_opened', BadText(), 'body'))

        def test_concurrent_send_is_dropped(self):
            entered = threading.Event()
            release = threading.Event()
            results = []

            def blocked(message):
                entered.set()
                release.wait(2)

            self.sender.send = blocked
            worker = threading.Thread(target=lambda: results.append(
                self.dispatcher.notify('order_opened', 'a', 'b')))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.now += 10
                self.assertFalse(self.dispatcher.notify('risk_halt', 'a', 'b'))
            finally:
                release.set()
                worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(results, [True])

        def test_telegram_rejection_is_contained(self):
            with patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN': 'offline-test',
                                        'TELEGRAM_CHAT_ID': '123'}, clear=True), \
                    patch.dict(globals(), {'_dispatcher': None}), \
                    patch.dict(globals(), {'_post': lambda *args: b'{"ok":false}'}), \
                    self.assertLogs(_LOGGER, level='WARNING') as logs:
                self.assertFalse(notify('order_closed', 'a', 'b'))
            self.assertNotIn('offline-test', '\n'.join(logs.output))

        def test_logging_failure_is_contained(self):
            with patch.object(_LOGGER, 'log', side_effect=RuntimeError('logger broken')):
                self.assertTrue(_Dispatcher(NoopSender()).notify('daily_report', 'a', 'b'))

        def test_http_payloads_offline(self):
            import io
            calls = []

            class FakeOpener:
                def open(self, request, timeout):
                    calls.append((request, timeout))
                    response = io.BytesIO(b'{"ok":true}')
                    response.status = 200
                    return response

            with patch('urllib.request.build_opener', return_value=FakeOpener()), \
                    patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN': 'offline-test',
                                            'TELEGRAM_CHAT_ID': '123'}, clear=True):
                telegram = TelegramSender()
                webhook = WebhookSender('http://localhost/fake')
                msg = {'event_type': 'order_opened', 'title': '开仓',
                       'body': '黄金' * 5000, 'level': 'info'}
                telegram.send(msg)
                webhook.send(msg)
            telegram_payload = json.loads(calls[0][0].data)
            self.assertEqual(telegram_payload['chat_id'], '123')
            self.assertLessEqual(len(telegram_payload['text'].encode('utf-16-le')) // 2, 4096)
            self.assertEqual(json.loads(calls[1][0].data), msg)
            self.assertTrue(all(timeout == 5.0 for _, timeout in calls))

        def test_public_configuration_failure_is_contained(self):
            with patch.dict(globals(), {'_dispatcher': None}), \
                    patch.dict(os.environ, {'NOTIFY_WEBHOOK_URL': 'invalid'}, clear=True), \
                    self.assertLogs(_LOGGER, level='WARNING'):
                self.assertFalse(notify('gateway_disconnect', '断线', '网关'))

    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(Tests))
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(_self_test())
