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
    NETWORK_MODE_LABELS,
    NETWORK_MODE_LOCAL,
    NETWORK_MODE_REMOTE,
    NETWORK_MODE_UNKNOWN,
    NETWORK_MODE_VPN,
    HealthChronicleSummary,
    HealthEvent,
    HourlyProfileEntry,
    PingHistoryBucket,
    PingHistorySummary,
    format_network_mode,
    normalize_network_mode,
)
from src.config import get_config_dir

logger = logging.getLogger("trafficbox.history")

_PRUNE_INTERVAL_SEC: float = 3600.0 * 6  # Rollup & prune every 6 hours
_WAL_SIZE_LIMIT_BYTES: int = 1024 * 1024  # Cap WAL file high-water mark at 1 MB
_SEVERE_STATUSES: tuple[str, ...] = ("offline", "zombie_wan", "dns_error", "lan_error")
_OUTAGE_STATUSES: frozenset[str] = frozenset({"offline", "zombie_wan", "lan_error"})
_NETWORK_MODE_ORDER: tuple[str, ...] = (
    NETWORK_MODE_LOCAL,
    NETWORK_MODE_REMOTE,
    NETWORK_MODE_VPN,
    NETWORK_MODE_UNKNOWN,
)


def _degraded_tag_priority(short_tag: str) -> int:
    """Rank degraded short tags so merged episodes keep the most severe symptom."""
    tag = (short_tag or "").strip().lower()
    if tag.startswith("verlust"):
        return 5
    if tag.startswith("nur ipv"):
        return 4
    if "dns" in tag:
        return 3
    if "ping" in tag or "latenz" in tag:
        return 2
    if "jitter" in tag:
        return 1
    return 0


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
            conn.execute(f"PRAGMA journal_size_limit={_WAL_SIZE_LIMIT_BYTES}")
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
                    network_mode      TEXT    NOT NULL DEFAULT 'unknown',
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
                    network_mode      TEXT    NOT NULL DEFAULT 'unknown',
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
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    start_ts     INTEGER NOT NULL,
                    end_ts       INTEGER,
                    status       TEXT    NOT NULL,
                    short_tag    TEXT    NOT NULL DEFAULT '',
                    reason       TEXT    NOT NULL DEFAULT '',
                    lan_ok       INTEGER,
                    ipv4_ok      INTEGER,
                    ipv6_ok      INTEGER,
                    dns_ok       INTEGER,
                    network_mode TEXT    NOT NULL DEFAULT 'unknown'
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
                ("network_mode", "TEXT NOT NULL DEFAULT 'unknown'"),
            )
            for table in ("ping_minute_stats", "ping_hourly_stats"):
                existing = {
                    str(r["name"])
                    for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
                }
                for col_name, col_def in extra_cols:
                    if col_name not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")

            ev_existing = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(health_events)").fetchall()
            }
            if "network_mode" not in ev_existing:
                conn.execute(
                    "ALTER TABLE health_events ADD COLUMN network_mode TEXT NOT NULL DEFAULT 'unknown'"
                )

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

    def _checkpoint_wal_locked(self) -> None:
        if self._conn is None:
            return
        try:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error as exc:
            logger.debug("WAL checkpoint skipped: %s", exc)

    def _close_locked(self) -> None:
        if self._conn is not None:
            try:
                self._checkpoint_wal_locked()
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
                    lan_ping_median, dns_median, dns_p95, dns_fail_count, network_mode
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    normalize_network_mode(bucket.network_mode),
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
        network_mode: str = NETWORK_MODE_UNKNOWN,
        now_ts: float | None = None,
    ) -> None:
        """Record one 1-second measurement tick into the active 1-minute bucket."""
        ts = time.time() if now_ts is None else float(now_ts)
        ep = (endpoint or "1.1.1.1").strip() or "1.1.1.1"
        mode = normalize_network_mode(network_mode)
        minute_ts = (int(ts) // 60) * 60

        with self._lock:
            if not self._enabled:
                return

            if self._active is not None and (
                self._active.bucket_ts != minute_ts
                or self._active.endpoint != ep
                or self._active.network_mode != mode
            ):
                self._flush_active_locked(min_samples=1)
                if (ts - self._last_prune_ts) >= _PRUNE_INTERVAL_SEC:
                    self._rollup_and_prune_locked(ts)

            if self._active is None:
                self._active = _ActiveMinuteBuffer(minute_ts, ep, network_mode=mode)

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
        network_mode: str = NETWORK_MODE_UNKNOWN,
        now_ts: float | None = None,
    ) -> None:
        """Record state transitions in health_events (coalescing same-status tag flaps)."""
        st = (status or "").strip().lower()
        if not st or st == "unknown":
            return
        ts = int(time.time() if now_ts is None else now_ts)
        mode = normalize_network_mode(network_mode)

        def _bool_int(v: bool | None) -> int | None:
            return None if v is None else (1 if v else 0)

        with self._lock:
            if not self._enabled:
                return
            if st == "stable":
                if self._open_event_id is not None:
                    self._close_open_event_locked(ts)
                return

            # Keep a single continuous episode while status stays identical (prevents tag flapping
            # like "Hoher Ping" <-> "DNS langsam" or "Verlust 78%" <-> "Verlust 67%").
            if self._open_event_id is not None and self._open_event_status == st:
                if (
                    st == "degraded"
                    and short_tag
                    and short_tag != self._open_event_tag
                    and _degraded_tag_priority(short_tag) > _degraded_tag_priority(self._open_event_tag)
                    and self._conn is not None
                ):
                    try:
                        self._conn.execute(
                            "UPDATE health_events SET short_tag = ?, reason = ? WHERE id = ? AND end_ts IS NULL",
                            (short_tag, reason or self._open_event_reason, self._open_event_id),
                        )
                        self._conn.commit()
                        self._open_event_tag = short_tag
                        if reason:
                            self._open_event_reason = reason
                    except sqlite3.Error as exc:
                        logger.warning("Failed to update open health event tag: %s", exc)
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
                        lan_ok, ipv4_ok, ipv6_ok, dns_ok, network_mode
                    ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        mode,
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
                    dns_fail_count,
                    network_mode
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
                        lan_ping_median, dns_median, dns_p95, dns_fail_count, network_mode
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        normalize_network_mode(agg.network_mode),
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
            self._checkpoint_wal_locked()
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
        network_mode: str | None = None,
        use_hourly: bool = False,
    ) -> list[PingHistoryBucket]:
        if not self.db_exists():
            return []
        if not self._ensure_open_locked() or self._conn is None:
            return []

        mode_filter = normalize_network_mode(network_mode) if network_mode else None
        extra_clauses = ""
        params_base: list[object] = [start_ts, end_ts]
        if endpoint:
            extra_clauses += " AND endpoint = ?"
            params_base.append(endpoint)
        if mode_filter:
            extra_clauses += " AND network_mode = ?"
            params_base.append(mode_filter)

        buckets: list[PingHistoryBucket] = []
        try:
            if not use_hourly:
                rows = self._conn.execute(
                    f"""
                    SELECT * FROM ping_minute_stats
                    WHERE bucket_ts >= ? AND bucket_ts <= ?{extra_clauses}
                    ORDER BY bucket_ts ASC
                    """,
                    params_base,
                ).fetchall()
                buckets = [self._row_to_bucket(r, 60) for r in rows]
            else:
                hourly_rows = self._conn.execute(
                    f"""
                    SELECT * FROM ping_hourly_stats
                    WHERE bucket_ts >= ? AND bucket_ts <= ?{extra_clauses}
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
                if mode_filter:
                    min_params.append(mode_filter)
                min_rows = self._conn.execute(
                    f"""
                    SELECT * FROM ping_minute_stats
                    WHERE bucket_ts >= ? AND bucket_ts <= ?{extra_clauses}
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
        network_mode: str | None = None,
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
                start_ts, now, endpoint=endpoint, network_mode=network_mode, use_hourly=use_hourly
            )
            filtered_curr = self._apply_idle_filter(raw_curr, idle_only)

            prev_med: float | None = None
            prev_jit: float | None = None
            if hours is not None:
                span = max(1, int(hours)) * 3600
                prev_start = start_ts - span
                prev_end = start_ts - 1
                raw_prev = self._fetch_raw_buckets_locked(
                    prev_start,
                    prev_end,
                    endpoint=endpoint,
                    network_mode=network_mode,
                    use_hourly=(hours * 2 > DETAIL_RETENTION_DAYS * 24),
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
        network_mode: str | None = None,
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
                start_ts, now, endpoint=endpoint, network_mode=network_mode, use_hourly=use_hourly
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

    def list_network_modes(self) -> list[str]:
        """Return ordered list of distinct network_mode values present in the database."""
        with self._lock:
            if not self.db_exists():
                return []
            if not self._ensure_open_locked() or self._conn is None:
                return []
            try:
                rows = self._conn.execute(
                    """
                    SELECT DISTINCT network_mode FROM ping_minute_stats
                    UNION
                    SELECT DISTINCT network_mode FROM ping_hourly_stats
                    UNION
                    SELECT DISTINCT network_mode FROM health_events
                    """
                ).fetchall()
                found = {normalize_network_mode(str(r[0])) for r in rows if r[0]}
                return [m for m in _NETWORK_MODE_ORDER if m in found]
            except sqlite3.Error as exc:
                logger.warning("Failed to list ping history network modes: %s", exc)
                return []

    def export_csv(
        self,
        target_path: Path,
        hours: int | None,
        *,
        endpoint: str | None = None,
        network_mode: str | None = None,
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
                    start_ts, now, endpoint=endpoint, network_mode=network_mode, use_hourly=use_hourly
                )
                buckets = self._apply_idle_filter(raw, idle_only)

        return write_buckets_csv(target_path, buckets)

    def query_health_events(
        self,
        hours: int | None,
        *,
        severe_only: bool = False,
        network_mode: str | None = None,
        limit: int = 200,
        now_ts: float | None = None,
    ) -> tuple[list[HealthEvent], HealthChronicleSummary]:
        """Query recorded health events and exact availability summary across the full window."""
        now = int(time.time() if now_ts is None else now_ts)
        mode_filter = normalize_network_mode(network_mode) if network_mode else None
        severe_placeholders = ", ".join("?" for _ in _SEVERE_STATUSES)

        with self._lock:
            if not self.db_exists():
                return [], HealthChronicleSummary()
            if not self._ensure_open_locked() or self._conn is None:
                return [], HealthChronicleSummary()

            start_ts = 0 if hours is None else max(0, now - max(1, int(hours)) * 3600)
            base_where = "(end_ts IS NULL OR end_ts >= ?) AND start_ts <= ?"
            base_params: list[object] = [start_ts, now]
            if mode_filter:
                base_where += " AND network_mode = ?"
                base_params.append(mode_filter)

            list_where = base_where
            list_params = list(base_params)
            if severe_only:
                list_where += f" AND status IN ({severe_placeholders})"
                list_params.extend(_SEVERE_STATUSES)

            try:
                rows = self._conn.execute(
                    f"""
                    SELECT * FROM health_events
                    WHERE {list_where}
                    ORDER BY start_ts DESC, id DESC
                    LIMIT ?
                    """,
                    [*list_params, max(1, int(limit))],
                ).fetchall()

                total_matching_events = int(
                    self._conn.execute(
                        f"SELECT COUNT(*) FROM health_events WHERE {list_where}",
                        list_params,
                    ).fetchone()[0]
                )

                severe_rows = self._conn.execute(
                    f"""
                    SELECT start_ts, end_ts, status FROM health_events
                    WHERE {base_where} AND status IN ({severe_placeholders})
                    ORDER BY start_ts ASC, id ASC
                    """,
                    [*base_params, *_SEVERE_STATUSES],
                ).fetchall()

                # Estimate monitored span from recorded buckets in the same window & network mode
                use_hourly = hours is None or int(hours) > (DETAIL_RETENTION_DAYS * 24)
                raw_buckets = self._fetch_raw_buckets_locked(
                    start_ts, now, endpoint=None, network_mode=mode_filter, use_hourly=use_hourly
                )
                monitored_sec = sum(b.bucket_seconds for b in raw_buckets)
            except sqlite3.Error as exc:
                logger.warning("Failed to query health events: %s", exc)
                return [], HealthChronicleSummary()

        def _int_bool(v: object) -> bool | None:
            return None if v is None else bool(int(v))

        events = [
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
                network_mode=normalize_network_mode(
                    str(r["network_mode"]) if "network_mode" in r.keys() and r["network_mode"] is not None else None
                ),
            )
            for r in rows
        ]

        # Compute exact outage count & merged downtime across ALL severe events in the window
        outage_count = 0
        downtime_intervals: list[tuple[int, int]] = []
        for r in severe_rows:
            if str(r["status"]) in _OUTAGE_STATUSES:
                outage_count += 1
            ev_start = max(start_ts, int(r["start_ts"]))
            ev_end = min(now, int(r["end_ts"]) if r["end_ts"] is not None else now)
            if ev_end > ev_start:
                downtime_intervals.append((ev_start, ev_end))

        merged_intervals: list[tuple[int, int]] = []
        for s_ts, e_ts in sorted(downtime_intervals):
            if merged_intervals and s_ts <= merged_intervals[-1][1]:
                prev_s, prev_e = merged_intervals[-1]
                merged_intervals[-1] = (prev_s, max(prev_e, e_ts))
            else:
                merged_intervals.append((s_ts, e_ts))
        total_downtime = sum(e_ts - s_ts for s_ts, e_ts in merged_intervals)

        if monitored_sec <= 0 and (total_matching_events > 0 or total_downtime > 0):
            monitored_sec = max(total_downtime, (now - start_ts) if start_ts > 0 else total_downtime)
        effective_monitored = max(monitored_sec, total_downtime)
        if effective_monitored > 0:
            uptime_pct = round(max(0.0, min(100.0, (1.0 - (total_downtime / effective_monitored)) * 100.0)), 2)
        else:
            uptime_pct = 100.0

        summary = HealthChronicleSummary(
            uptime_pct=uptime_pct,
            total_events=total_matching_events,
            outage_events=outage_count,
            total_downtime_sec=total_downtime,
            monitored_sec=effective_monitored,
        )
        return events, summary

    def export_events_csv(
        self,
        target_path: Path,
        hours: int | None,
        *,
        severe_only: bool = False,
        network_mode: str | None = None,
        now_ts: float | None = None,
    ) -> int:
        """Export recorded health events to a UTF-8 semicolon-delimited CSV file."""
        now = int(time.time() if now_ts is None else now_ts)
        events, _ = self.query_health_events(
            hours,
            severe_only=severe_only,
            network_mode=network_mode,
            limit=10_000,
            now_ts=now,
        )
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
