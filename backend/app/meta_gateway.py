"""PostgreSQL-coordinated Meta request pacing and provider cooldown.

Short transactions reserve request slots before network I/O. All API/worker
processes must point at the same database and app. No raw provider identifiers,
tokens, headers, or request URLs are persisted. Local rates are policy limits,
not an assertion about provider quotas.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import hmac
import json
import math
import time

from sqlalchemy import text

from .db import get_engine

RATE_CODES = {4,17,32,613,80001,80002,80003,80004,80005,80006}


class BudgetUnavailable(Exception):
    """Database reservation unavailable; fail closed."""


@dataclass(frozen=True)
class Bucket:
    key: str
    scope: str
    interval_ms: int


@dataclass(frozen=True)
class Usage:
    app: int | None = None
    business: int | None = None
    regain_seconds: int = 0
    retry_after_seconds: int = 0


def buckets(settings, token=None, page_id=None):
    def digest(value):
        return hashlib.sha256(value.encode("utf-8")).hexdigest()
    app = "meta:app:" + settings.facebook_app_id
    output = [Bucket(digest(app), "app", settings.meta_app_min_interval_ms)]
    if page_id:
        output.append(Bucket(digest(app + ":page:" + page_id), "page", settings.meta_page_min_interval_ms))
    elif token:
        secret_digest = hmac.new(settings.facebook_app_secret.encode(), token.encode(), hashlib.sha256).hexdigest()
        output.append(Bucket(digest(app + ":credential:" + secret_digest), "credential", settings.meta_page_min_interval_ms))
    return sorted(output, key=lambda b: b.key)


def _integer(value, maximum=1000):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return min(maximum, max(0, math.ceil(value)))


def _percent(value):
    if not isinstance(value, dict):
        return None
    values = [_integer(value.get(k)) for k in ("call_count", "total_cputime", "total_time")]
    return max((n for n in values if n is not None), default=None)


def _json_header(headers, name):
    raw = headers.get(name)
    if not isinstance(raw, str) or len(raw) > 65536:
        return None
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        return None


def parse_usage(headers, now=None):
    now = now or datetime.now(timezone.utc)
    app = _percent(_json_header(headers, "x-app-usage"))
    business = _json_header(headers, "x-business-use-case-usage")
    levels = []
    regain = 0
    if isinstance(business, dict):
        for records in list(business.values())[:32]:
            if not isinstance(records, list):
                continue
            for record in records[:32]:
                if not isinstance(record, dict):
                    continue
                value = _percent(record)
                if value is not None:
                    levels.append(value)
                minutes = _integer(record.get("estimated_time_to_regain_access"), 10080)
                if minutes is not None:
                    regain = max(regain, minutes * 60)
    retry = 0
    raw = headers.get("retry-after")
    if isinstance(raw, str) and len(raw) <= 128:
        try:
            retry = max(0, min(604800, int(raw)))
        except ValueError:
            try:
                dt = parsedate_to_datetime(raw)
                if dt.tzinfo is not None:
                    retry = max(0, min(604800, math.ceil((dt-now).total_seconds())))
            except (ValueError, TypeError, OverflowError):
                pass
    return Usage(app, max(levels, default=None), regain, retry)


def _pressure_delay(percent):
    if percent is None:
        return 0
    if percent >= 100:
        return 120
    if percent >= 90:
        return 30
    if percent >= 80:
        return 5
    return 0


def _lock_buckets(connection, limits):
    # Deterministic order avoids deadlocks across Page buckets sharing one app.
    result = []
    for bucket in limits:
        connection.execute(text("""INSERT INTO meta_rate_buckets(bucket_key,scope)
            VALUES (:key,:scope) ON CONFLICT (bucket_key) DO NOTHING"""), {"key":bucket.key,"scope":bucket.scope})
        row = connection.execute(text("""SELECT next_allowed_at,cooldown_until
            FROM meta_rate_buckets WHERE bucket_key=:key FOR UPDATE"""), {"key":bucket.key}).mappings().one()
        result.append((bucket,row))
    return result


def reserve(engine, limits):
    """Return wait seconds (0 = reserved). Do not hold locks or sleep on denial."""
    try:
        with engine.begin() as conn:
            locked = _lock_buckets(conn, limits)
            now = conn.execute(text("SELECT clock_timestamp()")).scalar_one()
            wait = max((max(row["next_allowed_at"],row["cooldown_until"])-now).total_seconds()
                       for _,row in locked)
            if wait > 0:
                for bucket,_ in locked:
                    conn.execute(text("""UPDATE meta_rate_buckets SET deferred_count=deferred_count+1,updated_at=:now
                        WHERE bucket_key=:key"""), {"key":bucket.key,"now":now})
                return max(0.01, wait)
            for bucket,_ in locked:
                conn.execute(text("""UPDATE meta_rate_buckets SET next_allowed_at=:next,
                    granted_count=granted_count+1,updated_at=:now WHERE bucket_key=:key"""),
                    {"key":bucket.key,"next":now+timedelta(milliseconds=bucket.interval_ms),"now":now})
            return 0
    except Exception:
        raise BudgetUnavailable("Shared Meta request budget unavailable") from None


def acquire(limits, *, wait_short=True):
    # Interactive/OAuth sequential requests may wait briefly for local spacing.
    # Never block a worker or HTTP request for a long provider cooldown.
    wait = reserve(get_engine(), limits)
    if wait_short and 0 < wait <= 1.5:
        time.sleep(wait + 0.02)
        wait = reserve(get_engine(), limits)
    return wait


def record(engine, limits, usage, throttled=False):
    """Merge cooldowns monotonically, persist sanitized metrics only."""
    try:
        with engine.begin() as conn:
            locked = _lock_buckets(conn, limits)
            now = conn.execute(text("SELECT clock_timestamp()")).scalar_one()
            for bucket,_ in locked:
                # No reliable mapping of all BUC header IDs to local Pages yet.
                # Conservatively slow the app when any returned BUC is pressured.
                level = max((n for n in (usage.app,usage.business) if n is not None),default=None)
                delay = max(_pressure_delay(level),usage.regain_seconds,
                            usage.retry_after_seconds,120 if throttled else 0)
                conn.execute(text("""UPDATE meta_rate_buckets SET
                    cooldown_until=greatest(cooldown_until,:until),
                    usage_percent=coalesce(CAST(:level AS integer),usage_percent),
                    usage_observed_at=CASE WHEN CAST(:level AS integer) IS NULL THEN usage_observed_at ELSE :now END,
                    throttled_count=throttled_count+:throttled,updated_at=:now
                    WHERE bucket_key=:key"""), {"key":bucket.key,"until":now+timedelta(seconds=delay),
                    "level":level,"now":now,"throttled":int(throttled)})
            return max(_pressure_delay(usage.app),_pressure_delay(usage.business),
                       usage.regain_seconds,usage.retry_after_seconds,120 if throttled else 0)
    except Exception:
        raise BudgetUnavailable("Shared Meta request budget unavailable") from None


def observe(limits, headers, status, error_code):
    return record(get_engine(), limits, parse_usage(headers), status==429 or error_code in RATE_CODES)
