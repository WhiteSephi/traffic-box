"""Data models and retention constants for long-term Ping, Jitter, and Health history."""

from __future__ import annotations

from dataclasses import dataclass
import time

from src.api.network_context import (
    NETWORK_MODE_LABELS,
    NETWORK_MODE_LOCAL,
    NETWORK_MODE_REMOTE,
    NETWORK_MODE_UNKNOWN,
    NETWORK_MODE_VPN,
    format_network_mode,
    normalize_network_mode,
)

DETAIL_RETENTION_DAYS: int = 30
IDLE_UTIL_MAX: float = 0.40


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
    network_mode: str = NETWORK_MODE_UNKNOWN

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
    network_mode: str = NETWORK_MODE_UNKNOWN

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
