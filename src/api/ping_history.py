"""Persistent SQLite long-term statistics store for Ping, Jitter, and Packet Loss."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime
import logging
import math
from pathlib import Path
import sqlite3
import threading
import time

from src.config import get_config_dir

logger = logging.getLogger("trafficbox.history")

DETAIL_RETENTION_DAYS: int = 30
IDLE_UTIL_MAX: float = 0.40
_PRUNE_INTERVAL_SEC: float = 3600.0 * 6  # Rollup & prune every 6 hours


@dataclass(frozen=True)
class PingHistoryBucket:
    """Aggregated ping, jitter, and loss metrics for one time bucket (minute or hour)."""

    bucket_ts: int
    endpoint: str
    sample_count: int
    loss_count: int
    ping_min: float | None
    ping_median: float | None
    ping_p95: float | None
    ping_max: float | None
    jitter_avg: float | None
    jitter_p95: float | None
    jitter_max: float | None
    idle_samples: int
    idle_ping_median: float | None
    idle_jitter_avg: float | None
    avg_util_pct: float
    bucket_seconds: int = 60
    lan_ping_median: float | None = None
    dns_median: float | None = None
    dns_p95: float | None = None
    dns_fail_count: int = 0

    @property
    def loss_pct(self) -> float:
        """Return packet loss percentage in [0.0, 100.0]."""
        if self.sample_count <= 0:
            return 0.0
        return round((self.loss_count / self.sample_count) * 100.0, 2)


@dataclass(frozen=True)
class PingHistorySummary:
    """KPI summary and previous-period delta across the queried time range."""

    median_ping_ms: float | None = None
    p95_ping_ms: float | None = None
    min_ping_ms: float | None = None
    max_ping_ms: float | None = None
    avg_jitter_ms: float | None = None
    max_jitter_ms: float | None = None
    loss_pct: float = 0.0
    total_samples: int = 0
    total_losses: int = 0
    prev_median_ping_ms: float | None = None
    prev_avg_jitter_ms: float | None = None
    bucket_count: int = 0


@dataclass(frozen=True)
class HourlyProfileEntry:
    """Aggregated ping, jitter, and loss metrics for a single hour of day (0..23)."""

    hour: int
    median_ping_ms: float | None
    avg_jitter_ms: float | None
    loss_pct: float
    bucket_count: int


@dataclass(frozen=True)
class HealthEvent:
    """Recorded internet health incident or degradation interval."""

    id: int
    start_ts: int
    end_ts: int | None
    status: str
    short_tag: str
    reason: str
    lan_ok: bool | None = None
    ipv4_ok: bool | None = None
    ipv6_ok: bool | None = None
    dns_ok: bool | None = None

    def duration_seconds(self, now_ts: int | None = None) -> int:
        """Return incident duration in seconds (using now_ts if still ongoing)."""
        end = self.end_ts if self.end_ts is not None else (int(time.time()) if now_ts is None else int(now_ts))
        return max(0, end - self.start_ts)


@dataclass(frozen=True)
class HealthChronicleSummary:
    """Availability and incident summary across the queried time range."""

    uptime_pct: float = 100.0
    total_events: int = 0
    outage_events: int = 0
    total_downtime_sec: int = 0
    monitored_sec: int = 0


def _percentile(sorted_vals: list[float], pct: float) -> float:
    """Compute percentile from a non-empty sorted list of floats."""
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    idx = min(n - 1, max(0, int(math.ceil(pct * n)) - 1))
    return sorted_vals[idx]


def _median(sorted_vals: list[float]) -> float:
    """Compute median from a non-empty sorted list of floats."""
    n = len(sorted_vals)
    mid = n // 2
    if n % 2 == 1:
        return sorted_vals[mid]
    return (sorted_vals[mid - 1] + sorted_vals[mid]) / 2.0


class _ActiveMinuteBuffer:
    """In-memory accumulator for the currently open 1-minute bucket."""

    __slots__ = (
        "bucket_ts",
        "endpoint",
        "sample_count",
        "loss_count",
        "pings",
        "jitters",
        "idle_pings",
        "idle_jitters",
        "lan_pings",
        "dns_latencies",
        "dns_fail_count",
        "util_sum",
    )

    def __init__(self, bucket_ts: int, endpoint: str) -> None:
        self.bucket_ts = bucket_ts
        self.endpoint = endpoint
        self.sample_count = 0
        self.loss_count = 0
        self.pings: list[float] = []
        self.jitters: list[float] = []
        self.idle_pings: list[float] = []
        self.idle_jitters: list[float] = []
        self.lan_pings: list[float] = []
        self.dns_latencies: list[float] = []
        self.dns_fail_count = 0
        self.util_sum: float = 0.0

    def add(
        self,
        ping_ms: float | None,
        jitter_ms: float,
        *,
        ping_lost: bool,
        line_utilization: float,
        lan_ping_ms: float | None = None,
        dns_ms: float | None = None,
        dns_ok: bool | None = None,
    ) -> None:
        self.sample_count += 1
        util = max(0.0, min(1.0, float(line_utilization)))
        self.util_sum += util
        is_idle = util < IDLE_UTIL_MAX

        if lan_ping_ms is not None and lan_ping_ms >= 0.0:
            self.lan_pings.append(float(lan_ping_ms))
        if dns_ok is False:
            self.dns_fail_count += 1
        elif dns_ms is not None and dns_ms >= 0.0:
            self.dns_latencies.append(float(dns_ms))

        if ping_lost or ping_ms is None:
            self.loss_count += 1
            return

        p = max(0.0, float(ping_ms))
        j = max(0.0, float(jitter_ms))
        self.pings.append(p)
        self.jitters.append(j)
        if is_idle:
            self.idle_pings.append(p)
            self.idle_jitters.append(j)

    def to_bucket(self) -> PingHistoryBucket:
        avg_util_pct = round((self.util_sum / self.sample_count) * 100.0, 1) if self.sample_count > 0 else 0.0

        if self.pings:
            sorted_p = sorted(self.pings)
            ping_min = round(sorted_p[0], 2)
            ping_median = round(_median(sorted_p), 2)
            ping_p95 = round(_percentile(sorted_p, 0.95), 2)
            ping_max = round(sorted_p[-1], 2)
        else:
            ping_min = ping_median = ping_p95 = ping_max = None

        if self.jitters:
            sorted_j = sorted(self.jitters)
            jitter_avg = round(sum(sorted_j) / len(sorted_j), 2)
            jitter_p95 = round(_percentile(sorted_j, 0.95), 2)
            jitter_max = round(sorted_j[-1], 2)
        else:
            jitter_avg = jitter_p95 = jitter_max = None

        if self.idle_pings:
            sorted_ip = sorted(self.idle_pings)
            idle_ping_median = round(_median(sorted_ip), 2)
        else:
            idle_ping_median = None

        if self.idle_jitters:
            idle_jitter_avg = round(sum(self.idle_jitters) / len(self.idle_jitters), 2)
        else:
            idle_jitter_avg = None

        lan_ping_median = round(_median(sorted(self.lan_pings)), 2) if self.lan_pings else None
        if self.dns_latencies:
            sorted_d = sorted(self.dns_latencies)
            dns_median = round(_median(sorted_d), 2)
            dns_p95 = round(_percentile(sorted_d, 0.95), 2)
        else:
            dns_median = dns_p95 = None

        return PingHistoryBucket(
            bucket_ts=self.bucket_ts,
            endpoint=self.endpoint,
            sample_count=self.sample_count,
            loss_count=self.loss_count,
            ping_min=ping_min,
            ping_median=ping_median,
            ping_p95=ping_p95,
            ping_max=ping_max,
            jitter_avg=jitter_avg,
            jitter_p95=jitter_p95,
            jitter_max=jitter_max,
            idle_samples=len(self.idle_pings),
            idle_ping_median=idle_ping_median,
            idle_jitter_avg=idle_jitter_avg,
            avg_util_pct=avg_util_pct,
            bucket_seconds=60,
            lan_ping_median=lan_ping_median,
            dns_median=dns_median,
            dns_p95=dns_p95,
            dns_fail_count=self.dns_fail_count,
        )


class PingHistoryStore:
    """Thread-safe SQLite store with 1-minute detail buckets and 1-hour long-term rollups.

    Strict Opt-In: When ``enabled`` is False, no SQLite connection is opened and no
    database file is created on disk until explicitly enabled.
    """

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        enabled: bool = False,
        retention_days: int = 90,
    ) -> None:
        self._db_path: Path = db_path or (get_config_dir() / "ping_history.db")
        self._enabled: bool = bool(enabled)
        self._retention_days: int = self._sanitize_retention(retention_days)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._active: _ActiveMinuteBuffer | None = None
        self._last_prune_ts: float = 0.0
        self._open_event_id: int | None = None
        self._open_event_status: str = ""
        self._open_event_tag: str = ""
        self._open_event_reason: str = ""

        if self._enabled:
            self._ensure_open_locked()
            self._rollup_and_prune_locked(time.time())

    @staticmethod
    def _sanitize_retention(days: int) -> int:
        try:
            d = int(days)
        except (ValueError, TypeError):
            return 90
        if d == 0:
            return 0
        return max(30, min(3650, d))

    @property
    def db_path(self) -> Path:
        """Return target path of the SQLite history database."""
        return self._db_path

    @property
    def is_enabled(self) -> bool:
        """Return True if long-term recording is currently enabled."""
        with self._lock:
            return self._enabled

    def db_exists(self) -> bool:
        """Return True if the database file already exists on disk (without creating it)."""
        try:
            return self._db_path.is_file()
        except OSError:
            return False

    def db_size_bytes(self) -> int:
        """Return total size in bytes of the DB file (and WAL if present), or 0 if absent."""
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self._db_path}{suffix}")
            try:
                if p.is_file():
                    total += p.stat().st_size
            except OSError:
                pass
        return total

    def configure(self, *, enabled: bool, retention_days: int) -> None:
        """Enable/disable recording and update retention policy safely at runtime."""
        new_enabled = bool(enabled)
        new_retention = self._sanitize_retention(retention_days)

        with self._lock:
            was_enabled = self._enabled
            self._retention_days = new_retention

            if was_enabled and not new_enabled:
                self._flush_active_locked(min_samples=5)
                self._close_open_event_locked(int(time.time()))
                self._enabled = False
                self._close_locked()
                return

            self._enabled = new_enabled
            if new_enabled:
                if self._ensure_open_locked():
                    self._rollup_and_prune_locked(time.time())

    def _ensure_open_locked(self) -> bool:
        """Open SQLite connection in WAL mode and create schema if needed."""
        if self._conn is not None:
            return True
        try:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                str(self._db_path),
                timeout=3.0,
                check_same_thread=False,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=3000")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ping_minute_stats (
                    bucket_ts         INTEGER NOT NULL,
                    endpoint          TEXT    NOT NULL,
                    sample_count      INTEGER NOT NULL,
                    loss_count        INTEGER NOT NULL,
                    ping_min          REAL,
                    ping_median       REAL,
                    ping_p95          REAL,
                    ping_max          REAL,
                    jitter_avg        REAL,
                    jitter_p95        REAL,
                    jitter_max        REAL,
                    idle_samples      INTEGER NOT NULL DEFAULT 0,
                    idle_ping_median  REAL,
                    idle_jitter_avg   REAL,
                    avg_util_pct      REAL    NOT NULL DEFAULT 0.0,
                    lan_ping_median   REAL,
                    dns_median        REAL,
                    dns_p95           REAL,
                    dns_fail_count    INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (bucket_ts, endpoint)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ping_minute_ts ON ping_minute_stats(bucket_ts)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ping_hourly_stats (
                    bucket_ts         INTEGER NOT NULL,
                    endpoint          TEXT    NOT NULL,
                    sample_count      INTEGER NOT NULL,
                    loss_count        INTEGER NOT NULL,
                    ping_min          REAL,
                    ping_median       REAL,
                    ping_p95          REAL,
                    ping_max          REAL,
                    jitter_avg        REAL,
                    jitter_p95        REAL,
                    jitter_max        REAL,
                    idle_samples      INTEGER NOT NULL DEFAULT 0,
                    idle_ping_median  REAL,
                    idle_jitter_avg   REAL,
                    avg_util_pct      REAL    NOT NULL DEFAULT 0.0,
                    lan_ping_median   REAL,
                    dns_median        REAL,
                    dns_p95           REAL,
                    dns_fail_count    INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (bucket_ts, endpoint)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ping_hourly_ts ON ping_hourly_stats(bucket_ts)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS health_events (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    start_ts   INTEGER NOT NULL,
                    end_ts     INTEGER,
                    status     TEXT    NOT NULL,
                    short_tag  TEXT    NOT NULL DEFAULT '',
                    reason     TEXT    NOT NULL DEFAULT '',
                    lan_ok     INTEGER,
                    ipv4_ok    INTEGER,
                    ipv6_ok    INTEGER,
                    dns_ok     INTEGER
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_health_events_start ON health_events(start_ts)"
            )

            # Backward-compatible schema migration for existing DBs
            extra_cols = (
                ("lan_ping_median", "REAL"),
                ("dns_median", "REAL"),
                ("dns_p95", "REAL"),
                ("dns_fail_count", "INTEGER NOT NULL DEFAULT 0"),
            )
            for table in ("ping_minute_stats", "ping_hourly_stats"):
                existing = {
                    str(r["name"])
                    for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
                for col_name, col_def in extra_cols:
                    if col_name not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")

            # Close any dangling open events left behind by an ungraceful process termination
            conn.execute(
                "UPDATE health_events SET end_ts = start_ts WHERE end_ts IS NULL"
            )
            conn.commit()
            self._conn = conn
            return True
        except (sqlite3.Error, OSError) as exc:
            logger.warning("Failed to open ping history DB (%s): %s", self._db_path, exc)
            self._conn = None
            return False

    def _close_locked(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except sqlite3.Error as exc:
                logger.warning("Error closing ping history DB: %s", exc)
            finally:
                self._conn = None

    def close(self) -> None:
        """Flush active buffer (if enabled) and close the SQLite connection."""
        with self._lock:
            if self._enabled:
                self._flush_active_locked(min_samples=5)
                self._close_open_event_locked(int(time.time()))
            self._close_locked()

    def flush(self, min_samples: int = 5) -> None:
        """Persist the current in-memory 1-minute bucket if it has enough samples."""
        with self._lock:
            if self._enabled:
                self._flush_active_locked(min_samples=min_samples)

    def _write_minute_bucket_locked(self, bucket: PingHistoryBucket) -> None:
        if not self._ensure_open_locked() or self._conn is None:
            return
        try:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO ping_minute_stats (
                    bucket_ts, endpoint, sample_count, loss_count,
                    ping_min, ping_median, ping_p95, ping_max,
                    jitter_avg, jitter_p95, jitter_max,
                    idle_samples, idle_ping_median, idle_jitter_avg, avg_util_pct,
                    lan_ping_median, dns_median, dns_p95, dns_fail_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    bucket.bucket_ts,
                    bucket.endpoint,
                    bucket.sample_count,
                    bucket.loss_count,
                    bucket.ping_min,
                    bucket.ping_median,
                    bucket.ping_p95,
                    bucket.ping_max,
                    bucket.jitter_avg,
                    bucket.jitter_p95,
                    bucket.jitter_max,
                    bucket.idle_samples,
                    bucket.idle_ping_median,
                    bucket.idle_jitter_avg,
                    bucket.avg_util_pct,
                    bucket.lan_ping_median,
                    bucket.dns_median,
                    bucket.dns_p95,
                    bucket.dns_fail_count,
                ),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            logger.warning("Failed to write ping minute bucket: %s", exc)

    def _flush_active_locked(self, *, min_samples: int = 1) -> None:
        if self._active is None:
            return
        buf = self._active
        self._active = None
        if buf.sample_count < min_samples:
            return
        self._write_minute_bucket_locked(buf.to_bucket())

    def record_sample(
        self,
        ping_ms: float | None,
        jitter_ms: float,
        *,
        ping_lost: bool,
        line_utilization: float,
        endpoint: str,
        lan_ping_ms: float | None = None,
        dns_ms: float | None = None,
        dns_ok: bool | None = None,
        now_ts: float | None = None,
    ) -> None:
        """Record one 1-second measurement tick into the active 1-minute bucket."""
        ts = time.time() if now_ts is None else float(now_ts)
        ep = (endpoint or "1.1.1.1").strip() or "1.1.1.1"
        minute_ts = (int(ts) // 60) * 60

        with self._lock:
            if not self._enabled:
                return

            if self._active is not None and (
                self._active.bucket_ts != minute_ts or self._active.endpoint != ep
            ):
                self._flush_active_locked(min_samples=1)
                if (ts - self._last_prune_ts) >= _PRUNE_INTERVAL_SEC:
                    self._rollup_and_prune_locked(ts)

            if self._active is None:
                self._active = _ActiveMinuteBuffer(minute_ts, ep)

            self._active.add(
                ping_ms,
                jitter_ms,
                ping_lost=ping_lost,
                line_utilization=line_utilization,
                lan_ping_ms=lan_ping_ms,
                dns_ms=dns_ms,
                dns_ok=dns_ok,
            )

    def _close_open_event_locked(self, end_ts: int) -> None:
        if self._open_event_id is None or self._conn is None:
            self._open_event_id = None
            self._open_event_status = ""
            self._open_event_tag = ""
            self._open_event_reason = ""
            return
        try:
            self._conn.execute(
                "UPDATE health_events SET end_ts = ? WHERE id = ? AND end_ts IS NULL",
                (int(end_ts), self._open_event_id),
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            logger.warning("Failed to close open health event: %s", exc)
        finally:
            self._open_event_id = None
            self._open_event_status = ""
            self._open_event_tag = ""
            self._open_event_reason = ""

    def record_health_status(
        self,
        status: str,
        *,
        short_tag: str = "",
        reason: str = "",
        lan_ok: bool | None = None,
        ipv4_ok: bool | None = None,
        ipv6_ok: bool | None = None,
        dns_ok: bool | None = None,
        now_ts: float | None = None,
    ) -> None:
        """Record state transitions in health_events (only writes when status changes)."""
        st = (status or "").strip().lower()
        if not st or st == "unknown":
            return
        ts = int(time.time() if now_ts is None else now_ts)

        def _bool_int(v: bool | None) -> int | None:
            return None if v is None else (1 if v else 0)

        with self._lock:
            if not self._enabled:
                return
            if st == "stable":
                if self._open_event_id is not None:
                    self._close_open_event_locked(ts)
                return

            if (
                self._open_event_id is not None
                and self._open_event_status == st
                and self._open_event_tag == short_tag
            ):
                return

            if self._open_event_id is not None:
                self._close_open_event_locked(ts)

            if not self._ensure_open_locked() or self._conn is None:
                return
            try:
                cur = self._conn.execute(
                    """
                    INSERT INTO health_events (
                        start_ts, end_ts, status, short_tag, reason,
                        lan_ok, ipv4_ok, ipv6_ok, dns_ok
                    ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts,
                        st,
                        short_tag,
                        reason,
                        _bool_int(lan_ok),
                        _bool_int(ipv4_ok),
                        _bool_int(ipv6_ok),
                        _bool_int(dns_ok),
                    ),
                )
                self._conn.commit()
                self._open_event_id = cur.lastrowid
                self._open_event_status = st
                self._open_event_tag = short_tag
                self._open_event_reason = reason
            except sqlite3.Error as exc:
                logger.warning("Failed to record health event: %s", exc)

    def rollup_and_prune(self, now_ts: float | None = None) -> None:
        """Roll up completed hours into hourly archive and prune expired records."""
        ts = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            if not self._enabled and not self.db_exists():
                return
            if self._ensure_open_locked():
                self._rollup_and_prune_locked(ts)

    def _rollup_and_prune_locked(self, now_ts: float) -> None:
        if self._conn is None:
            return
        self._last_prune_ts = now_ts
        current_hour_ts = (int(now_ts) // 3600) * 3600

        try:
            # 1. Roll up all completed hours (< current_hour_ts) from minute_stats into hourly_stats
            rows = self._conn.execute(
                """
                SELECT
                    (bucket_ts / 3600) * 3600 AS hour_ts,
                    endpoint,
                    sample_count,
                    loss_count,
                    ping_min,
                    ping_median,
                    ping_p95,
                    ping_max,
                    jitter_avg,
                    jitter_p95,
                    jitter_max,
                    idle_samples,
                    idle_ping_median,
                    idle_jitter_avg,
                    avg_util_pct,
                    lan_ping_median,
                    dns_median,
                    dns_p95,
                    dns_fail_count
                FROM ping_minute_stats
                WHERE bucket_ts < ?
                ORDER BY hour_ts ASC, endpoint ASC, bucket_ts ASC
                """,
                (current_hour_ts,),
            ).fetchall()

            grouped: dict[tuple[int, str], list[sqlite3.Row]] = {}
            for r in rows:
                grouped.setdefault((int(r["hour_ts"]), str(r["endpoint"])), []).append(r)

            for (hour_ts, ep), grp in grouped.items():
                agg = self._aggregate_rows(grp, bucket_ts=hour_ts, endpoint=ep, bucket_seconds=3600)
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO ping_hourly_stats (
                        bucket_ts, endpoint, sample_count, loss_count,
                        ping_min, ping_median, ping_p95, ping_max,
                        jitter_avg, jitter_p95, jitter_max,
                        idle_samples, idle_ping_median, idle_jitter_avg, avg_util_pct,
                        lan_ping_median, dns_median, dns_p95, dns_fail_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        agg.bucket_ts,
                        agg.endpoint,
                        agg.sample_count,
                        agg.loss_count,
                        agg.ping_min,
                        agg.ping_median,
                        agg.ping_p95,
                        agg.ping_max,
                        agg.jitter_avg,
                        agg.jitter_p95,
                        agg.jitter_max,
                        agg.idle_samples,
                        agg.idle_ping_median,
                        agg.idle_jitter_avg,
                        agg.avg_util_pct,
                        agg.lan_ping_median,
                        agg.dns_median,
                        agg.dns_p95,
                        agg.dns_fail_count,
                    ),
                )

            # 2. Prune 1-minute detail table beyond DETAIL_RETENTION_DAYS (always 30 days)
            detail_cutoff = int(now_ts) - (DETAIL_RETENTION_DAYS * 86400)
            self._conn.execute(
                "DELETE FROM ping_minute_stats WHERE bucket_ts < ?",
                (detail_cutoff,),
            )

            # 3. Prune 1-hour archive & closed health events if retention_days > 0 (0 = unlimited)
            if self._retention_days > 0:
                hourly_cutoff = int(now_ts) - (self._retention_days * 86400)
                self._conn.execute(
                    "DELETE FROM ping_hourly_stats WHERE bucket_ts < ?",
                    (hourly_cutoff,),
                )
                self._conn.execute(
                    "DELETE FROM health_events WHERE start_ts < ? AND end_ts IS NOT NULL",
                    (hourly_cutoff,),
                )

            self._conn.commit()
        except sqlite3.Error as exc:
            logger.warning("Failed during rollup/prune of ping history: %s", exc)

    @staticmethod
    def _row_to_bucket(row: sqlite3.Row, bucket_seconds: int) -> PingHistoryBucket:
        return PingHistoryBucket(
            bucket_ts=int(row["bucket_ts"]),
            endpoint=str(row["endpoint"]),
            sample_count=int(row["sample_count"]),
            loss_count=int(row["loss_count"]),
            ping_min=row["ping_min"],
            ping_median=row["ping_median"],
            ping_p95=row["ping_p95"],
            ping_max=row["ping_max"],
            jitter_avg=row["jitter_avg"],
            jitter_p95=row["jitter_p95"],
            jitter_max=row["jitter_max"],
            idle_samples=int(row["idle_samples"]),
            idle_ping_median=row["idle_ping_median"],
            idle_jitter_avg=row["idle_jitter_avg"],
            avg_util_pct=float(row["avg_util_pct"]),
            bucket_seconds=bucket_seconds,
            lan_ping_median=row["lan_ping_median"],
            dns_median=row["dns_median"],
            dns_p95=row["dns_p95"],
            dns_fail_count=int(row["dns_fail_count"] or 0),
        )

    @staticmethod
    def _aggregate_rows(
        rows: list[sqlite3.Row] | list[PingHistoryBucket],
        *,
        bucket_ts: int,
        endpoint: str,
        bucket_seconds: int,
    ) -> PingHistoryBucket:
        total_samples = 0
        total_losses = 0
        total_idle = 0
        util_weighted = 0.0

        p_mins: list[float] = []
        p_meds: list[float] = []
        p_p95s: list[float] = []
        p_maxs: list[float] = []

        j_avgs: list[tuple[float, int]] = []
        j_p95s: list[float] = []
        j_maxs: list[float] = []

        idle_p_meds: list[float] = []
        idle_j_avgs: list[tuple[float, int]] = []
        lan_meds: list[float] = []
        dns_meds: list[float] = []
        dns_p95s: list[float] = []
        total_dns_fails = 0

        for r in rows:
            if isinstance(r, PingHistoryBucket):
                sc = r.sample_count
                lc = r.loss_count
                pmin, pmed, pp95, pmax = r.ping_min, r.ping_median, r.ping_p95, r.ping_max
                javg, jp95, jmax = r.jitter_avg, r.jitter_p95, r.jitter_max
                isc = r.idle_samples
                ipmed, ijavg = r.idle_ping_median, r.idle_jitter_avg
                util = r.avg_util_pct
                lmed, dmed, dp95, dfail = r.lan_ping_median, r.dns_median, r.dns_p95, r.dns_fail_count
            else:
                sc = int(r["sample_count"])
                lc = int(r["loss_count"])
                pmin, pmed, pp95, pmax = r["ping_min"], r["ping_median"], r["ping_p95"], r["ping_max"]
                javg, jp95, jmax = r["jitter_avg"], r["jitter_p95"], r["jitter_max"]
                isc = int(r["idle_samples"])
                ipmed, ijavg = r["idle_ping_median"], r["idle_jitter_avg"]
                util = float(r["avg_util_pct"])
                lmed = r["lan_ping_median"]
                dmed = r["dns_median"]
                dp95 = r["dns_p95"]
                dfail = int(r["dns_fail_count"] or 0)

            total_samples += sc
            total_losses += lc
            total_idle += isc
            total_dns_fails += dfail
            util_weighted += util * sc
            valid_sc = max(1, sc - lc)

            if pmin is not None:
                p_mins.append(float(pmin))
            if pmed is not None:
                p_meds.append(float(pmed))
            if pp95 is not None:
                p_p95s.append(float(pp95))
            if pmax is not None:
                p_maxs.append(float(pmax))

            if javg is not None:
                j_avgs.append((float(javg), valid_sc))
            if jp95 is not None:
                j_p95s.append(float(jp95))
            if jmax is not None:
                j_maxs.append(float(jmax))

            if ipmed is not None:
                idle_p_meds.append(float(ipmed))
            if ijavg is not None and isc > 0:
                idle_j_avgs.append((float(ijavg), isc))
            if lmed is not None:
                lan_meds.append(float(lmed))
            if dmed is not None:
                dns_meds.append(float(dmed))
            if dp95 is not None:
                dns_p95s.append(float(dp95))

        avg_util = round(util_weighted / total_samples, 1) if total_samples > 0 else 0.0

        ping_min = round(min(p_mins), 2) if p_mins else None
        ping_median = round(_median(sorted(p_meds)), 2) if p_meds else None
        ping_p95 = round(_percentile(sorted(p_p95s), 0.95), 2) if p_p95s else None
        ping_max = round(max(p_maxs), 2) if p_maxs else None

        if j_avgs:
            w_sum = sum(w for _, w in j_avgs)
            jitter_avg = round(sum(v * w for v, w in j_avgs) / w_sum, 2) if w_sum > 0 else None
        else:
            jitter_avg = None
        jitter_p95 = round(_percentile(sorted(j_p95s), 0.95), 2) if j_p95s else None
        jitter_max = round(max(j_maxs), 2) if j_maxs else None

        idle_ping_median = round(_median(sorted(idle_p_meds)), 2) if idle_p_meds else None
        if idle_j_avgs:
            iw_sum = sum(w for _, w in idle_j_avgs)
            idle_jitter_avg = round(sum(v * w for v, w in idle_j_avgs) / iw_sum, 2) if iw_sum > 0 else None
        else:
            idle_jitter_avg = None

        lan_ping_median = round(_median(sorted(lan_meds)), 2) if lan_meds else None
        dns_median = round(_median(sorted(dns_meds)), 2) if dns_meds else None
        dns_p95 = round(_percentile(sorted(dns_p95s), 0.95), 2) if dns_p95s else None

        return PingHistoryBucket(
            bucket_ts=bucket_ts,
            endpoint=endpoint,
            sample_count=total_samples,
            loss_count=total_losses,
            ping_min=ping_min,
            ping_median=ping_median,
            ping_p95=ping_p95,
            ping_max=ping_max,
            jitter_avg=jitter_avg,
            jitter_p95=jitter_p95,
            jitter_max=jitter_max,
            idle_samples=total_idle,
            idle_ping_median=idle_ping_median,
            idle_jitter_avg=idle_jitter_avg,
            avg_util_pct=avg_util,
            bucket_seconds=bucket_seconds,
            lan_ping_median=lan_ping_median,
            dns_median=dns_median,
            dns_p95=dns_p95,
            dns_fail_count=total_dns_fails,
        )

    def _fetch_raw_buckets_locked(
        self,
        start_ts: int,
        end_ts: int,
        *,
        endpoint: str | None = None,
        use_hourly: bool = False,
    ) -> list[PingHistoryBucket]:
        if not self.db_exists():
            return []
        if not self._ensure_open_locked() or self._conn is None:
            return []

        ep_clause = " AND endpoint = ?" if endpoint else ""
        params_base: list[object] = [start_ts, end_ts]
        if endpoint:
            params_base.append(endpoint)

        buckets: list[PingHistoryBucket] = []
        try:
            if not use_hourly:
                rows = self._conn.execute(
                    f"""
                    SELECT * FROM ping_minute_stats
                    WHERE bucket_ts >= ? AND bucket_ts <= ?{ep_clause}
                    ORDER BY bucket_ts ASC
                    """,
                    params_base,
                ).fetchall()
                buckets = [self._row_to_bucket(r, 60) for r in rows]
            else:
                hourly_rows = self._conn.execute(
                    f"""
                    SELECT * FROM ping_hourly_stats
                    WHERE bucket_ts >= ? AND bucket_ts <= ?{ep_clause}
                    ORDER BY bucket_ts ASC
                    """,
                    params_base,
                ).fetchall()
                buckets = [self._row_to_bucket(r, 3600) for r in hourly_rows]
                last_hour_ts = buckets[-1].bucket_ts if buckets else -1

                # Append recent un-rolled minutes from minute_stats grouped by hour
                min_start = max(start_ts, last_hour_ts + 3600) if last_hour_ts >= 0 else start_ts
                min_params: list[object] = [min_start, end_ts]
                if endpoint:
                    min_params.append(endpoint)
                min_rows = self._conn.execute(
                    f"""
                    SELECT * FROM ping_minute_stats
                    WHERE bucket_ts >= ? AND bucket_ts <= ?{ep_clause}
                    ORDER BY bucket_ts ASC
                    """,
                    min_params,
                ).fetchall()
                if min_rows:
                    grouped: dict[tuple[int, str], list[sqlite3.Row]] = {}
                    for r in min_rows:
                        h_ts = (int(r["bucket_ts"]) // 3600) * 3600
                        grouped.setdefault((h_ts, str(r["endpoint"])), []).append(r)
                    for (h_ts, ep), grp in sorted(grouped.items()):
                        buckets.append(
                            self._aggregate_rows(grp, bucket_ts=h_ts, endpoint=ep, bucket_seconds=3600)
                        )
        except sqlite3.Error as exc:
            logger.warning("Failed to query ping history: %s", exc)
            return []

        return buckets

    @staticmethod
    def _apply_idle_filter(buckets: list[PingHistoryBucket], idle_only: bool) -> list[PingHistoryBucket]:
        if not idle_only:
            return buckets
        filtered: list[PingHistoryBucket] = []
        for b in buckets:
            if b.idle_samples > 0 and b.idle_ping_median is not None:
                filtered.append(
                    PingHistoryBucket(
                        bucket_ts=b.bucket_ts,
                        endpoint=b.endpoint,
                        sample_count=b.sample_count,
                        loss_count=b.loss_count,
                        ping_min=b.ping_min,
                        ping_median=b.idle_ping_median,
                        ping_p95=b.ping_p95,
                        ping_max=b.ping_max,
                        jitter_avg=b.idle_jitter_avg,
                        jitter_p95=b.jitter_p95,
                        jitter_max=b.jitter_max,
                        idle_samples=b.idle_samples,
                        idle_ping_median=b.idle_ping_median,
                        idle_jitter_avg=b.idle_jitter_avg,
                        avg_util_pct=b.avg_util_pct,
                        bucket_seconds=b.bucket_seconds,
                        lan_ping_median=b.lan_ping_median,
                        dns_median=b.dns_median,
                        dns_p95=b.dns_p95,
                        dns_fail_count=b.dns_fail_count,
                    )
                )
            else:
                # Keep bucket slot for loss visibility & gap accuracy, mask latency under load
                filtered.append(
                    PingHistoryBucket(
                        bucket_ts=b.bucket_ts,
                        endpoint=b.endpoint,
                        sample_count=b.sample_count,
                        loss_count=b.loss_count,
                        ping_min=None,
                        ping_median=None,
                        ping_p95=None,
                        ping_max=None,
                        jitter_avg=None,
                        jitter_p95=None,
                        jitter_max=None,
                        idle_samples=0,
                        idle_ping_median=None,
                        idle_jitter_avg=None,
                        avg_util_pct=b.avg_util_pct,
                        bucket_seconds=b.bucket_seconds,
                        lan_ping_median=b.lan_ping_median,
                        dns_median=b.dns_median,
                        dns_p95=b.dns_p95,
                        dns_fail_count=b.dns_fail_count,
                    )
                )
        return filtered

    def _downsample_buckets(
        self,
        buckets: list[PingHistoryBucket],
        max_points: int,
    ) -> list[PingHistoryBucket]:
        if not buckets or max_points <= 0 or len(buckets) <= max_points:
            return buckets

        span_sec = max(60, buckets[-1].bucket_ts - buckets[0].bucket_ts)
        raw_step = max(60, int(math.ceil(span_sec / float(max_points))))
        base_unit = buckets[0].bucket_seconds
        step_sec = max(base_unit, int(math.ceil(raw_step / base_unit)) * base_unit)

        grouped: dict[int, list[PingHistoryBucket]] = {}
        for b in buckets:
            slot = (b.bucket_ts // step_sec) * step_sec
            grouped.setdefault(slot, []).append(b)

        result: list[PingHistoryBucket] = []
        for slot in sorted(grouped.keys()):
            grp = grouped[slot]
            ep = grp[0].endpoint
            result.append(
                self._aggregate_rows(grp, bucket_ts=slot, endpoint=ep, bucket_seconds=step_sec)
            )
        return result

    @staticmethod
    def _compute_summary(
        buckets: list[PingHistoryBucket],
        *,
        prev_median_ping: float | None = None,
        prev_avg_jitter: float | None = None,
    ) -> PingHistorySummary:
        if not buckets:
            return PingHistorySummary(
                prev_median_ping_ms=prev_median_ping,
                prev_avg_jitter_ms=prev_avg_jitter,
            )

        total_samples = sum(b.sample_count for b in buckets)
        total_losses = sum(b.loss_count for b in buckets)
        loss_pct = round((total_losses / total_samples) * 100.0, 2) if total_samples > 0 else 0.0

        meds = sorted(b.ping_median for b in buckets if b.ping_median is not None)
        p95s = sorted(b.ping_p95 for b in buckets if b.ping_p95 is not None)
        mins = [b.ping_min for b in buckets if b.ping_min is not None]
        maxs = [b.ping_max for b in buckets if b.ping_max is not None]
        jit_avgs = [b.jitter_avg for b in buckets if b.jitter_avg is not None]
        jit_maxs = [b.jitter_max for b in buckets if b.jitter_max is not None]

        return PingHistorySummary(
            median_ping_ms=round(_median(meds), 2) if meds else None,
            p95_ping_ms=round(_percentile(p95s, 0.95), 2) if p95s else None,
            min_ping_ms=round(min(mins), 2) if mins else None,
            max_ping_ms=round(max(maxs), 2) if maxs else None,
            avg_jitter_ms=round(sum(jit_avgs) / len(jit_avgs), 2) if jit_avgs else None,
            max_jitter_ms=round(max(jit_maxs), 2) if jit_maxs else None,
            loss_pct=loss_pct,
            total_samples=total_samples,
            total_losses=total_losses,
            prev_median_ping_ms=prev_median_ping,
            prev_avg_jitter_ms=prev_avg_jitter,
            bucket_count=len(buckets),
        )

    def query_range(
        self,
        hours: int | None,
        *,
        endpoint: str | None = None,
        idle_only: bool = False,
        max_points: int = 360,
        now_ts: float | None = None,
    ) -> tuple[list[PingHistoryBucket], PingHistorySummary]:
        """Query aggregated buckets and KPI summary for the requested lookback window."""
        now = int(time.time() if now_ts is None else now_ts)

        with self._lock:
            if not self.db_exists():
                return [], PingHistorySummary()

            if hours is None:
                start_ts = 0
                use_hourly = True
            else:
                h = max(1, int(hours))
                start_ts = now - (h * 3600)
                use_hourly = h > (DETAIL_RETENTION_DAYS * 24)

            raw_curr = self._fetch_raw_buckets_locked(
                start_ts, now, endpoint=endpoint, use_hourly=use_hourly
            )
            filtered_curr = self._apply_idle_filter(raw_curr, idle_only)

            prev_med: float | None = None
            prev_jit: float | None = None
            if hours is not None:
                span = max(1, int(hours)) * 3600
                prev_start = start_ts - span
                prev_end = start_ts - 1
                raw_prev = self._fetch_raw_buckets_locked(
                    prev_start, prev_end, endpoint=endpoint, use_hourly=(hours * 2 > DETAIL_RETENTION_DAYS * 24)
                )
                filtered_prev = self._apply_idle_filter(raw_prev, idle_only)
                prev_sum = self._compute_summary(filtered_prev)
                prev_med = prev_sum.median_ping_ms
                prev_jit = prev_sum.avg_jitter_ms

            summary = self._compute_summary(
                filtered_curr,
                prev_median_ping=prev_med,
                prev_avg_jitter=prev_jit,
            )
            chart_buckets = self._downsample_buckets(filtered_curr, max_points)
            return chart_buckets, summary

    def query_hourly_profile(
        self,
        hours: int | None,
        *,
        endpoint: str | None = None,
        idle_only: bool = False,
        now_ts: float | None = None,
    ) -> list[HourlyProfileEntry]:
        """Group stored measurements by local hour of day (00..23)."""
        now = int(time.time() if now_ts is None else now_ts)
        with self._lock:
            if not self.db_exists():
                return [HourlyProfileEntry(h, None, None, 0.0, 0) for h in range(24)]

            if hours is None:
                start_ts = 0
                use_hourly = True
            else:
                h = max(1, int(hours))
                start_ts = now - (h * 3600)
                use_hourly = h > (DETAIL_RETENTION_DAYS * 24)

            raw = self._fetch_raw_buckets_locked(
                start_ts, now, endpoint=endpoint, use_hourly=use_hourly
            )
            filtered = self._apply_idle_filter(raw, idle_only)

        by_hour: dict[int, list[PingHistoryBucket]] = {h: [] for h in range(24)}
        for b in filtered:
            hr = datetime.fromtimestamp(b.bucket_ts).hour
            by_hour[hr].append(b)

        entries: list[HourlyProfileEntry] = []
        for hr in range(24):
            grp = by_hour[hr]
            if not grp:
                entries.append(HourlyProfileEntry(hr, None, None, 0.0, 0))
                continue
            meds = sorted(b.ping_median for b in grp if b.ping_median is not None)
            jits = [b.jitter_avg for b in grp if b.jitter_avg is not None]
            sc = sum(b.sample_count for b in grp)
            lc = sum(b.loss_count for b in grp)
            entries.append(
                HourlyProfileEntry(
                    hour=hr,
                    median_ping_ms=round(_median(meds), 2) if meds else None,
                    avg_jitter_ms=round(sum(jits) / len(jits), 2) if jits else None,
                    loss_pct=round((lc / sc) * 100.0, 2) if sc > 0 else 0.0,
                    bucket_count=len(grp),
                )
            )
        return entries

    def list_endpoints(self) -> list[str]:
        """Return sorted list of distinct ping endpoints present in the database."""
        with self._lock:
            if not self.db_exists():
                return []
            if not self._ensure_open_locked() or self._conn is None:
                return []
            try:
                rows = self._conn.execute(
                    """
                    SELECT DISTINCT endpoint FROM ping_minute_stats
                    UNION
                    SELECT DISTINCT endpoint FROM ping_hourly_stats
                    ORDER BY endpoint ASC
                    """
                ).fetchall()
                return [str(r[0]) for r in rows if r[0]]
            except sqlite3.Error as exc:
                logger.warning("Failed to list ping history endpoints: %s", exc)
                return []

    def export_csv(
        self,
        target_path: Path,
        hours: int | None,
        *,
        endpoint: str | None = None,
        idle_only: bool = False,
        now_ts: float | None = None,
    ) -> int:
        """Export queried buckets to a UTF-8 semicolon-delimited CSV file. Returns row count."""
        now = int(time.time() if now_ts is None else now_ts)
        with self._lock:
            if not self.db_exists():
                buckets: list[PingHistoryBucket] = []
            else:
                if hours is None:
                    start_ts = 0
                    use_hourly = True
                else:
                    h = max(1, int(hours))
                    start_ts = now - (h * 3600)
                    use_hourly = h > (DETAIL_RETENTION_DAYS * 24)
                raw = self._fetch_raw_buckets_locked(
                    start_ts, now, endpoint=endpoint, use_hourly=use_hourly
                )
                buckets = self._apply_idle_filter(raw, idle_only)

        target_path.parent.mkdir(parents=True, exist_ok=True)
        with target_path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh, delimiter=";")
            writer.writerow(
                [
                    "timestamp_iso",
                    "endpoint",
                    "bucket_seconds",
                    "samples",
                    "losses",
                    "loss_pct",
                    "ping_min_ms",
                    "ping_median_ms",
                    "ping_p95_ms",
                    "ping_max_ms",
                    "jitter_avg_ms",
                    "jitter_p95_ms",
                    "jitter_max_ms",
                    "idle_samples",
                    "idle_ping_median_ms",
                    "idle_jitter_avg_ms",
                    "avg_utilization_pct",
                    "lan_ping_median_ms",
                    "dns_median_ms",
                    "dns_p95_ms",
                    "dns_fail_count",
                ]
            )
            for b in buckets:
                iso_ts = datetime.fromtimestamp(b.bucket_ts).isoformat(timespec="seconds")
                writer.writerow(
                    [
                        iso_ts,
                        b.endpoint,
                        b.bucket_seconds,
                        b.sample_count,
                        b.loss_count,
                        b.loss_pct,
                        b.ping_min if b.ping_min is not None else "",
                        b.ping_median if b.ping_median is not None else "",
                        b.ping_p95 if b.ping_p95 is not None else "",
                        b.ping_max if b.ping_max is not None else "",
                        b.jitter_avg if b.jitter_avg is not None else "",
                        b.jitter_p95 if b.jitter_p95 is not None else "",
                        b.jitter_max if b.jitter_max is not None else "",
                        b.idle_samples,
                        b.idle_ping_median if b.idle_ping_median is not None else "",
                        b.idle_jitter_avg if b.idle_jitter_avg is not None else "",
                        b.avg_util_pct,
                        b.lan_ping_median if b.lan_ping_median is not None else "",
                        b.dns_median if b.dns_median is not None else "",
                        b.dns_p95 if b.dns_p95 is not None else "",
                        b.dns_fail_count,
                    ]
                )
        return len(buckets)

    def query_health_events(
        self,
        hours: int | None,
        *,
        severe_only: bool = False,
        limit: int = 200,
        now_ts: float | None = None,
    ) -> tuple[list[HealthEvent], HealthChronicleSummary]:
        """Query recorded health events and availability summary for the requested window."""
        now = int(time.time() if now_ts is None else now_ts)
        with self._lock:
            if not self.db_exists():
                return [], HealthChronicleSummary()
            if not self._ensure_open_locked() or self._conn is None:
                return [], HealthChronicleSummary()

            start_ts = 0 if hours is None else max(0, now - max(1, int(hours)) * 3600)
            try:
                rows = self._conn.execute(
                    """
                    SELECT * FROM health_events
                    WHERE (end_ts IS NULL OR end_ts >= ?) AND start_ts <= ?
                    ORDER BY start_ts DESC
                    LIMIT ?
                    """,
                    (start_ts, now, max(1, int(limit))),
                ).fetchall()

                # Estimate monitored span from recorded buckets in the same window
                use_hourly = hours is None or int(hours) > (DETAIL_RETENTION_DAYS * 24)
                raw_buckets = self._fetch_raw_buckets_locked(
                    start_ts, now, endpoint=None, use_hourly=use_hourly
                )
                monitored_sec = sum(b.bucket_seconds for b in raw_buckets)
            except sqlite3.Error as exc:
                logger.warning("Failed to query health events: %s", exc)
                return [], HealthChronicleSummary()

        def _int_bool(v: object) -> bool | None:
            return None if v is None else bool(int(v))

        all_events = [
            HealthEvent(
                id=int(r["id"]),
                start_ts=int(r["start_ts"]),
                end_ts=int(r["end_ts"]) if r["end_ts"] is not None else None,
                status=str(r["status"]),
                short_tag=str(r["short_tag"] or ""),
                reason=str(r["reason"] or ""),
                lan_ok=_int_bool(r["lan_ok"]),
                ipv4_ok=_int_bool(r["ipv4_ok"]),
                ipv6_ok=_int_bool(r["ipv6_ok"]),
                dns_ok=_int_bool(r["dns_ok"]),
            )
            for r in rows
        ]

        severe_statuses = {"offline", "zombie_wan", "dns_error", "lan_error"}
        outage_statuses = {"offline", "zombie_wan", "lan_error"}

        # Compute downtime & uptime across all events overlapping the window
        total_downtime = 0
        outage_count = 0
        for ev in all_events:
            if ev.status in outage_statuses:
                outage_count += 1
            if ev.status in severe_statuses:
                ev_start = max(start_ts, ev.start_ts)
                ev_end = min(now, ev.end_ts if ev.end_ts is not None else now)
                if ev_end > ev_start:
                    total_downtime += ev_end - ev_start

        if monitored_sec <= 0 and all_events:
            monitored_sec = max(total_downtime, (now - start_ts) if start_ts > 0 else total_downtime)
        effective_monitored = max(monitored_sec, total_downtime)
        if effective_monitored > 0:
            uptime_pct = round(max(0.0, min(100.0, (1.0 - (total_downtime / effective_monitored)) * 100.0)), 2)
        else:
            uptime_pct = 100.0

        filtered = [ev for ev in all_events if (not severe_only or ev.status in severe_statuses)]
        summary = HealthChronicleSummary(
            uptime_pct=uptime_pct,
            total_events=len(filtered),
            outage_events=outage_count,
            total_downtime_sec=total_downtime,
            monitored_sec=effective_monitored,
        )
        return filtered, summary

    def export_events_csv(
        self,
        target_path: Path,
        hours: int | None,
        *,
        severe_only: bool = False,
        now_ts: float | None = None,
    ) -> int:
        """Export recorded health events to a UTF-8 semicolon-delimited CSV file."""
        now = int(time.time() if now_ts is None else now_ts)
        events, _ = self.query_health_events(hours, severe_only=severe_only, limit=10_000, now_ts=now)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with target_path.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh, delimiter=";")
            writer.writerow(
                [
                    "start_iso",
                    "end_iso",
                    "duration_seconds",
                    "status",
                    "short_tag",
                    "reason",
                    "lan_ok",
                    "ipv4_ok",
                    "ipv6_ok",
                    "dns_ok",
                ]
            )
            for ev in events:
                s_iso = datetime.fromtimestamp(ev.start_ts).isoformat(timespec="seconds")
                e_iso = (
                    datetime.fromtimestamp(ev.end_ts).isoformat(timespec="seconds")
                    if ev.end_ts is not None
                    else "laufend"
                )
                writer.writerow(
                    [
                        s_iso,
                        e_iso,
                        ev.duration_seconds(now),
                        ev.status,
                        ev.short_tag,
                        ev.reason,
                        "" if ev.lan_ok is None else ev.lan_ok,
                        "" if ev.ipv4_ok is None else ev.ipv4_ok,
                        "" if ev.ipv6_ok is None else ev.ipv6_ok,
                        "" if ev.dns_ok is None else ev.dns_ok,
                    ]
                )
        return len(events)

    def delete_database(self) -> None:
        """Close the DB, discard active buffer, and remove all SQLite files from disk."""
        with self._lock:
            self._active = None
            self._open_event_id = None
            self._open_event_status = ""
            self._open_event_tag = ""
            self._open_event_reason = ""
            self._close_locked()
            for suffix in ("", "-wal", "-shm"):
                p = Path(f"{self._db_path}{suffix}")
                try:
                    p.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("Failed to delete %s: %s", p, exc)
