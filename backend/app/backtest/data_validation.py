"""
Data validation for OHLC bar data (XAUUSD and generic symbols).

Validates a CSV file or a pandas DataFrame of bars with columns
``time, open, high, low, close, volume`` against the project rules:

* required columns present
* timestamps parseable and monotonically increasing (no duplicates,
  no out-of-order rows)
* no NaN / non-numeric prices
* no zero or negative prices
* ``high >= low`` on every row
* ``open`` and ``close`` inside ``[low, high]`` on every row
* interval gaps listed; weekend gaps (Fri -> Mon, market closed) are
  allowed and do NOT fail validation, other unexpected gaps are
  reported in ``gaps`` and, when they are large / non-weekend, also
  surfaced as errors depending on ``strict_gaps``
* row count and date range reported
* price precision defaults to two decimals (XAUUSD); configurable for other feeds

Report dict (always returned, never raises for bad *data* — bad data
is reported; only programming errors / unreadable files raise via
``errors`` in the report as well for CSV loading failures)::

    {
        "ok": bool,              # True iff errors is empty
        "rows": int,             # number of data rows
        "start": str | None,     # ISO timestamp of first bar
        "end": str | None,       # ISO timestamp of last bar
        "gaps": [                # every interval larger than expected
            {
                "index": int,            # row index of the bar after gap
                "from": str,             # ISO timestamp before gap
                "to": str,               # ISO timestamp after gap
                "gap_minutes": float,
                "missing_bars": int,     # estimated missing bars (0 if unknown)
                "is_weekend_gap": bool,
                "kind": str,             # "weekend" | "gap"
            }, ...
        ],
        "errors": [str, ...],    # human-readable problems, empty if ok
        # extra diagnostic fields (additive, safe to ignore):
        "columns": [str, ...],
        "interval_minutes": float | None,  # inferred / expected interval
        "duplicates": int,
        "warnings": [str, ...],
    }

Only pandas / numpy / stdlib are used.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Union

import numpy as np
import pandas as pd

__all__ = [
    "validate_dataframe",
    "validate_csv",
    "validate_bars",
    "validate_data",
    "validate_ohlc",
    "REQUIRED_COLUMNS",
    "OHLC_COLUMNS",
]

REQUIRED_COLUMNS = ["time", "open", "high", "low", "close", "volume"]
ALL_BAR_COLUMNS = ["time", "open", "high", "low", "close", "volume"]
OHLC_COLUMNS = ["open", "high", "low", "close"]

# Tolerance for open/close within [low, high] comparisons (float noise).
_EPS = 1e-9

_TIMEFRAME_MINUTES = {
    "M1": 1, "1M": 1, "M5": 5, "5M": 5, "M15": 15, "15M": 15,
    "M30": 30, "30M": 30, "H1": 60, "1H": 60, "H4": 240, "4H": 240,
    "D1": 1440, "1D": 1440, "D": 1440, "W1": 10080, "1W": 10080,
}


def _parse_timeframe(timeframe: Optional[Union[str, int, float]]) -> Optional[float]:
    if timeframe is None:
        return None
    if isinstance(timeframe, (int, float)):
        return float(timeframe)
    key = str(timeframe).strip().upper()
    if key in _TIMEFRAME_MINUTES:
        return float(_TIMEFRAME_MINUTES[key])
    # Plain number as string, e.g. "5" meaning 5 minutes.
    try:
        return float(key)
    except (TypeError, ValueError):
        return None


def _empty_report(errors: List[str], columns: Optional[List[str]] = None) -> Dict[str, Any]:
    return {
        "ok": False,
        "rows": 0,
        "start": None,
        "end": None,
        "gaps": [],
        "errors": list(errors),
        "columns": list(columns or []),
        "interval_minutes": None,
        "duplicates": 0,
        "warnings": [],
    }


def _is_weekend_gap(start_ts: pd.Timestamp, end_ts: pd.Timestamp) -> bool:
    """True if the gap spans a weekend market closure.

    Heuristic: a single closure starts on Friday/Saturday and ends on
    Sunday/Monday, lasting at most 3 days and 6 hours. Longer outages
    containing missing weekdays must not be exempted just for spanning Saturday.
    Gold / FX markets typically close Fri ~22:00 UTC and reopen
    Sun ~22:00 / Mon 00:00, so a Fri->Mon gap of ~2-3 days is normal.
    """
    try:
        s_wd = int(start_ts.weekday())  # Mon=0 .. Sun=6
        e_wd = int(end_ts.weekday())
    except Exception:
        return False
    return (s_wd in (4, 5) and e_wd in (6, 0)
            and pd.Timedelta(0) < end_ts - start_ts <= pd.Timedelta(days=3, hours=6))


def validate_dataframe(
    df: Any,
    expected_interval_minutes: Optional[float] = None,
    timeframe: Optional[Union[str, int, float]] = None,
    strict_gaps: bool = False,
    max_error_samples: int = 20,
    price_precision: Optional[int] = 2,
) -> Dict[str, Any]:
    """Validate a bars DataFrame. Returns the report dict described above.

    Parameters
    ----------
    df:
        pandas DataFrame with columns time, open, high, low, close, volume.
    expected_interval_minutes:
        Expected bar interval in minutes. If omitted, inferred from
        the most common timestamp difference.
    timeframe:
        Alternative way to pass the interval: "M5", "M15", "H1", ...
        or a number of minutes. Ignored if
        ``expected_interval_minutes`` is given.
    strict_gaps:
        When True, non-weekend gaps are also added to ``errors``
        (and therefore make ``ok`` False). When False (default) gaps
        are listed in ``gaps`` only — data with a holiday gap can
        still be ``ok``. Weekend gaps are never errors either way.
    price_precision:
        Maximum price decimal places, default 2 for XAUUSD. Pass None
        to disable tick-precision validation for synthetic/generic data.
    """
    errors: List[str] = []
    warnings: List[str] = []
    gaps: List[Dict[str, Any]] = []

    if df is None:
        return _empty_report(["dataframe is None"])

    if not isinstance(df, pd.DataFrame):
        # Try to coerce array-like / list-of-dicts input.
        try:
            df = pd.DataFrame(df)
        except Exception as exc:  # pragma: no cover - defensive
            return _empty_report([f"input is not a DataFrame: {exc}"])

    columns = [str(c) for c in df.columns]
    rows = int(len(df))

    if rows == 0:
        errors.append("no rows: dataset is empty")
        return {
            "ok": False,
            "rows": 0,
            "start": None,
            "end": None,
            "gaps": [],
            "errors": errors,
            "columns": columns,
            "interval_minutes": None,
            "duplicates": 0,
            "warnings": warnings,
        }

    # --- required columns -------------------------------------------------
    # Normalise column names for lookup but keep original frame.
    lower_map = {str(c).strip().lower(): c for c in df.columns}
    missing = [c for c in REQUIRED_COLUMNS if c not in lower_map]
    if missing:
        errors.append(f"missing required columns: {missing}")
        # Cannot do further meaningful checks without time/OHLC.
        return {
            "ok": False,
            "rows": rows,
            "start": None,
            "end": None,
            "gaps": [],
            "errors": errors,
            "columns": columns,
            "interval_minutes": None,
            "duplicates": 0,
            "warnings": warnings,
        }
    work = df.copy()
    # Work on canonical column names.
    rename = {lower_map[c]: c for c in ALL_BAR_COLUMNS if c in lower_map}
    work = work.rename(columns=rename)

    # --- timestamps -------------------------------------------------------
    raw_time = work["time"]
    times = pd.to_datetime(raw_time, errors="coerce", utc=True)
    n_bad_time = int(times.isna().sum())
    if n_bad_time > 0:
        bad_idx = list(np.flatnonzero(times.isna().to_numpy())[:max_error_samples])
        errors.append(
            f"unparseable timestamps: {n_bad_time} row(s), first indices {bad_idx}"
        )

    valid_times = times.dropna()
    start = str(valid_times.iloc[0]) if len(valid_times) else None
    end = str(valid_times.iloc[-1]) if len(valid_times) else None

    duplicates = 0
    interval_minutes: Optional[float] = _parse_timeframe(timeframe)
    if expected_interval_minutes is not None:
        try:
            interval_minutes = float(expected_interval_minutes)
        except (TypeError, ValueError):
            warnings.append(
                f"invalid expected_interval_minutes: {expected_interval_minutes!r}"
            )
            interval_minutes = None

    if interval_minutes is not None and (not np.isfinite(interval_minutes) or interval_minutes <= 0):
        errors.append("expected bar interval must be finite and positive")
        interval_minutes = None

    if len(valid_times) >= 2 and times.isna().sum() == 0:
        diffs = times.diff().dropna()
        diff_seconds = diffs.dt.total_seconds().to_numpy(dtype=float)

        # Monotonic (strictly increasing expected; duplicates flagged).
        n_nonpositive = int(np.sum(diff_seconds <= 0))
        duplicates = int(times.duplicated().sum())
        n_decreasing = int(np.sum(diff_seconds < 0))
        if n_decreasing > 0:
            bad = list(np.flatnonzero(diff_seconds < 0)[:max_error_samples])
            # diff index i corresponds to row i+1.
            errors.append(
                f"timestamps not monotonic: {n_decreasing} decreasing step(s), "
                f"first at rows {[int(i) + 1 for i in bad]}"
            )
        if duplicates > 0:
            bad = list(np.flatnonzero(diff_seconds == 0)[:max_error_samples])
            errors.append(
                f"duplicate timestamps: {duplicates} duplicate step(s), "
                f"first at rows {[int(i) + 1 for i in bad]}"
            )

        # Infer interval from the modal positive diff when not supplied.
        positive = diff_seconds[diff_seconds > 0]
        if interval_minutes is None and len(positive):
            vals, counts = np.unique(np.round(positive, 6), return_counts=True)
            interval_minutes = float(vals[int(np.argmax(counts))] / 60.0)

        # --- gaps ---------------------------------------------------------
        if interval_minutes and interval_minutes > 0:
            expected_seconds = interval_minutes * 60.0
            # A gap is anything clearly larger than one interval.
            gap_mask = diff_seconds > expected_seconds * 1.5
            for pos in np.flatnonzero(gap_mask):
                from_ts = times.iloc[int(pos)]
                to_ts = times.iloc[int(pos) + 1]
                gap_min = float(diff_seconds[int(pos)] / 60.0)
                weekend = _is_weekend_gap(from_ts, to_ts)
                missing_bars = int(round(diff_seconds[int(pos)] / expected_seconds)) - 1
                gaps.append(
                    {
                        "index": int(pos) + 1,
                        "from": str(from_ts),
                        "to": str(to_ts),
                        "gap_minutes": gap_min,
                        "missing_bars": max(missing_bars, 0),
                        "is_weekend_gap": bool(weekend),
                        "kind": "weekend" if weekend else "gap",
                    }
                )
                if strict_gaps and not weekend:
                    errors.append(
                        f"gap at row {int(pos) + 1}: {from_ts} -> {to_ts} "
                        f"({gap_min:.1f} min, ~{max(missing_bars, 0)} missing bars)"
                    )
        elif n_nonpositive == 0:
            warnings.append("could not infer bar interval; gap check skipped")

    # --- numeric prices ---------------------------------------------------
    numeric: Dict[str, np.ndarray] = {}
    for col in OHLC_COLUMNS:
        series = pd.to_numeric(work[col], errors="coerce")
        n_bad = int((~np.isfinite(series)).sum())
        if n_bad > 0:
            errors.append(f"column {col}: {n_bad} non-finite/non-numeric value(s)")
        numeric[col] = series.to_numpy(dtype=float)

    if price_precision is not None:
        if (isinstance(price_precision, bool) or not isinstance(price_precision, (int, np.integer))
                or not 0 <= price_precision <= 10):
            errors.append("price_precision must be an integer from 0 to 10, or None")
        else:
            scale = 10.0 ** price_precision
            for col, arr in numeric.items():
                scaled = arr[np.isfinite(arr)] * scale
                bad = int(np.sum(np.abs(scaled - np.rint(scaled)) > 1e-6))
                if bad:
                    errors.append(f"column {col}: {bad} price(s) exceed precision {price_precision} decimals")

    if "volume" in work.columns:
        vol = pd.to_numeric(work["volume"], errors="coerce")
        n_bad_vol = int((~np.isfinite(vol)).sum())
        if n_bad_vol > 0:
            errors.append(f"column volume: {n_bad_vol} non-finite/non-numeric value(s)")
        n_neg_vol = int(np.nansum(vol.to_numpy(dtype=float) < 0))
        if n_neg_vol > 0:
            errors.append(f"column volume: {n_neg_vol} negative value(s)")

    o, h, l, c = numeric["open"], numeric["high"], numeric["low"], numeric["close"]

    # Zero / negative prices (NaN already reported; NaN comparisons are False).
    for name, arr in (("open", o), ("high", h), ("low", l), ("close", c)):
        n_nonpos = int(np.sum(arr <= 0))
        if n_nonpos > 0:
            bad = list(np.flatnonzero(arr <= 0)[:max_error_samples])
            errors.append(
                f"column {name}: {n_nonpos} zero/negative price(s), "
                f"first indices {[int(i) for i in bad]}"
            )

    # high >= low
    bad_hl = np.flatnonzero(h + _EPS < l)
    if len(bad_hl) > 0:
        errors.append(
            f"high < low on {len(bad_hl)} row(s), "
            f"first indices {[int(i) for i in bad_hl[:max_error_samples]]}"
        )

    # open / close within [low, high]
    for name, arr in (("open", o), ("close", c)):
        bad_range = np.flatnonzero((arr + _EPS < l) | (arr - _EPS > h))
        if len(bad_range) > 0:
            errors.append(
                f"{name} outside [low, high] on {len(bad_range)} row(s), "
                f"first indices {[int(i) for i in bad_range[:max_error_samples]]}"
            )

    return {
        "ok": len(errors) == 0,
        "rows": rows,
        "start": start,
        "end": end,
        "gaps": gaps,
        "errors": errors,
        "columns": columns,
        "interval_minutes": interval_minutes,
        "duplicates": int(duplicates),
        "warnings": warnings,
        "price_precision": price_precision,
    }


def validate_csv(
    path: Union[str, os.PathLike],
    expected_interval_minutes: Optional[float] = None,
    timeframe: Optional[Union[str, int, float]] = None,
    strict_gaps: bool = False,
    price_precision: Optional[int] = 2,
) -> Dict[str, Any]:
    """Load a CSV file and validate it. Load failures are reported, not raised."""
    p = os.fspath(path) if path is not None else ""
    if not p or not os.path.isfile(p):
        return _empty_report([f"file not found: {p}"])
    try:
        df = pd.read_csv(p)
    except Exception as exc:
        return _empty_report([f"failed to read csv {p}: {exc}"])
    # Normalise header casing/whitespace so Time/TIME etc. still validate.
    df.columns = [str(c).strip().lower() for c in df.columns]
    report = validate_dataframe(
        df,
        expected_interval_minutes=expected_interval_minutes,
        timeframe=timeframe,
        strict_gaps=strict_gaps,
        price_precision=price_precision,
    )
    report["path"] = str(p)
    return report


def validate_bars(
    source: Any,
    expected_interval_minutes: Optional[float] = None,
    timeframe: Optional[Union[str, int, float]] = None,
    strict_gaps: bool = False,
    price_precision: Optional[int] = 2,
) -> Dict[str, Any]:
    """Dispatcher: accepts a DataFrame or a CSV path and validates it."""
    if isinstance(source, (str, os.PathLike)):
        return validate_csv(
            source,
            expected_interval_minutes=expected_interval_minutes,
            timeframe=timeframe,
            strict_gaps=strict_gaps,
            price_precision=price_precision,
        )
    return validate_dataframe(
        source,
        expected_interval_minutes=expected_interval_minutes,
        timeframe=timeframe,
        strict_gaps=strict_gaps,
        price_precision=price_precision,
    )


# Convenient aliases used by demo / other stages.
validate_data = validate_bars
validate_ohlc = validate_bars
