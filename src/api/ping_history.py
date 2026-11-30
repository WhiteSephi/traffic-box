"""Persistent SQLite long-term statistics store for Ping, Jitter, and Packet Loss."""

from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import sqlite3
import threading
import time

from src.api.ping_history_analytics import (
    _ActiveMinuteBuffer,
    _median,
    aggregate_rows,
    apply_idle_filter,
    compute_summary,
    downsample_buckets,
    row_to_bucket,
    write_buckets_csv,
    write_events_csv,
)
from src.api.ping_history_models import (
    DETAIL_RETENTION_DAYS,
    IDLE_UTIL_MAX,
    HealthChronicleSummary,
    HealthEvent,
    HourlyProfileEntry,
    PingHistoryBucket,
    PingHistorySummary,
)
from src.config import get_config_dir

logger = logging.getLogger("trafficbox.history")

_PRUNE_INTERVAL_SEC: float = 3600.0 * 6  # Rollup & prune every 6 hours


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
        return row_to_bucket(row, bucket_seconds)

    @staticmethod
    def _aggregate_rows(
        rows: list[sqlite3.Row] | list[PingHistoryBucket],
        *,
        bucket_ts: int,
        endpoint: str,
        bucket_seconds: int,
    ) -> PingHistoryBucket:
        return aggregate_rows(
            rows, bucket_ts=bucket_ts, endpoint=endpoint, bucket_seconds=bucket_seconds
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
        return apply_idle_filter(buckets, idle_only)

    def _downsample_buckets(
        self,
        buckets: list[PingHistoryBucket],
        max_points: int,
    ) -> list[PingHistoryBucket]:
        return downsample_buckets(buckets, max_points)

    @staticmethod
    def _compute_summary(
        buckets: list[PingHistoryBucket],
        *,
        prev_median_ping: float | None = None,
        prev_avg_jitter: float | None = None,
    ) -> PingHistorySummary:
        return compute_summary(
            buckets,
            prev_median_ping=prev_median_ping,
            prev_avg_jitter=prev_avg_jitter,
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

        return write_buckets_csv(target_path, buckets)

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
        return write_events_csv(target_path, events, now)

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
