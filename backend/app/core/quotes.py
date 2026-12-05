"""Read-only spot quote poller backed by the public gold-api.com endpoint."""

from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional
from urllib.request import Request, urlopen

SPOT_URL = "https://api.gold-api.com/price/XAU"
SPOT_SOURCE_LABEL = "国际现货金价 · 瑞士报价参考"
POLL_INTERVAL_SECONDS = 1.0
REQUEST_TIMEOUT_SECONDS = 3.0
STALE_AFTER_SECONDS = 10.0


def _iso_utc(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _timestamp(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        result = float(value)
        if math.isfinite(result):
            return result / 1000.0 if result > 1e12 else result
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        numeric = float(text)
    except ValueError:
        numeric = None
    if numeric is not None:
        return _timestamp(numeric)
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def fetch_spot() -> Dict[str, Any]:
    """Fetch one upstream response using only the Python standard library."""
    request = Request(SPOT_URL, headers={"Accept": "application/json"})
    with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        payload = response.read()
    data = json.loads(payload.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid spot response")
    return data


@dataclass(frozen=True)
class _SpotSample:
    price: float
    updated_at: Optional[str]
    updated_epoch: Optional[float]
    fetched_epoch: float


class SpotPoller:
    """One-second poller with a last-good cache and injectable fetcher/clock."""

    def __init__(self, fetcher: Optional[Callable[[], Any]] = None,
                 clock: Callable[[], float] = time.time,
                 interval: float = POLL_INTERVAL_SECONDS,
                 stale_after: float = STALE_AFTER_SECONDS) -> None:
        self.fetcher = fetcher or fetch_spot
        self.clock = clock
        self.interval = float(interval)
        self.stale_after = float(stale_after)
        if not math.isfinite(self.interval) or self.interval <= 0:
            raise ValueError("poll interval must be positive")
        if not math.isfinite(self.stale_after) or self.stale_after <= 0:
            raise ValueError("stale threshold must be positive")
        self._sample: Optional[_SpotSample] = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def poll_once(self) -> bool:
        """Attempt one fetch; leave the last-good cache untouched on failure."""
        try:
            payload = self.fetcher()
            if not isinstance(payload, dict):
                return False
            raw_price = payload.get("price")
            if isinstance(raw_price, bool):
                return False
            price = float(raw_price)
            if not math.isfinite(price) or price <= 0:
                return False
            raw_updated = next((payload.get(key) for key in
                                ("updatedAt", "updated_at", "timestamp", "time")
                                if payload.get(key) is not None), None)
            updated_epoch = _timestamp(raw_updated)
            fetched_epoch = float(self.clock())
            if not math.isfinite(fetched_epoch):
                return False
            sample = _SpotSample(
                price=price,
                updated_at=_iso_utc(updated_epoch) if updated_epoch is not None else None,
                updated_epoch=updated_epoch,
                fetched_epoch=fetched_epoch,
            )
        except Exception:
            return False
        with self._lock:
            self._sample = sample
        return True

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            sample = self._sample
        if sample is None:
            return {
                "source_label": SPOT_SOURCE_LABEL,
                "source": "gold-api.com",
                "price": None,
                "updated_at": None,
                "fetched_at": None,
                "stale_seconds": None,
                "live": False,
            }
        now = float(self.clock())
        if sample.updated_epoch is None:
            stale_seconds = None
            live = False
        else:
            stale_seconds = max(0.0, now - sample.updated_epoch)
            live = stale_seconds <= self.stale_after
        return {
            "source_label": SPOT_SOURCE_LABEL,
            "source": "gold-api.com",
            "price": sample.price,
            "updated_at": sample.updated_at,
            "fetched_at": _iso_utc(sample.fetched_epoch),
            "stale_seconds": stale_seconds,
            "live": live,
        }

    def start(self) -> bool:
        """Start background polling once; first request is made immediately."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="gold-spot-poller", daemon=True)
            self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=REQUEST_TIMEOUT_SECONDS + self.interval)
        with self._lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            self.poll_once()
            delay = max(0.0, self.interval - (time.monotonic() - started))
            if self._stop.wait(delay):
                return


__all__ = [
    "SPOT_URL", "SPOT_SOURCE_LABEL", "POLL_INTERVAL_SECONDS",
    "REQUEST_TIMEOUT_SECONDS", "STALE_AFTER_SECONDS", "SpotPoller",
    "fetch_spot",
]
