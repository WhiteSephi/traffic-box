"""Pure aggregation, filtering, downsampling, summary, and CSV export helpers for Ping history."""

from __future__ import annotations

import csv
from datetime import datetime
import math
from pathlib import Path
import sqlite3

from src.api.ping_history_models import (
    IDLE_UTIL_MAX,
    NETWORK_MODE_UNKNOWN,
    HealthEvent,
    PingHistoryBucket,
    PingHistorySummary,
    normalize_network_mode,
)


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
        "network_mode",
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

    def __init__(self, bucket_ts: int, endpoint: str, network_mode: str = NETWORK_MODE_UNKNOWN) -> None:
        self.bucket_ts = bucket_ts
        self.endpoint = endpoint
        self.network_mode = normalize_network_mode(network_mode)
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
            network_mode=self.network_mode,
        )


def row_to_bucket(row: sqlite3.Row, bucket_seconds: int) -> PingHistoryBucket:
    """Convert a SQLite row from minute/hourly stats into a PingHistoryBucket."""
    keys = row.keys()
    raw_mode = row["network_mode"] if "network_mode" in keys else NETWORK_MODE_UNKNOWN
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
        network_mode=normalize_network_mode(str(raw_mode) if raw_mode is not None else None),
    )


def aggregate_rows(
    rows: list[sqlite3.Row] | list[PingHistoryBucket],
    *,
    bucket_ts: int,
    endpoint: str,
    bucket_seconds: int,
) -> PingHistoryBucket:
    """Aggregate multiple rows or buckets into a single summary bucket."""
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
    mode_weights: dict[str, int] = {}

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
            nmode = normalize_network_mode(r.network_mode)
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
            r_keys = r.keys()
            raw_m = r["network_mode"] if "network_mode" in r_keys else NETWORK_MODE_UNKNOWN
            nmode = normalize_network_mode(str(raw_m) if raw_m is not None else None)

        mode_weights[nmode] = mode_weights.get(nmode, 0) + max(1, sc)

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

    known_modes = {k: v for k, v in mode_weights.items() if k != NETWORK_MODE_UNKNOWN}
    dominant_mode = (
        max(known_modes.items(), key=lambda kv: kv[1])[0]
        if known_modes
        else (max(mode_weights.items(), key=lambda kv: kv[1])[0] if mode_weights else NETWORK_MODE_UNKNOWN)
    )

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
        network_mode=dominant_mode,
    )


def apply_idle_filter(buckets: list[PingHistoryBucket], idle_only: bool) -> list[PingHistoryBucket]:
    """When idle_only is True, replace latency metrics with idle-only values or mask loaded slots."""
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
                    network_mode=b.network_mode,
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
                    network_mode=b.network_mode,
                )
            )
    return filtered


def downsample_buckets(
    buckets: list[PingHistoryBucket],
    max_points: int,
) -> list[PingHistoryBucket]:
    """Coarsen buckets into larger uniform time slots when len(buckets) > max_points."""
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
            aggregate_rows(grp, bucket_ts=slot, endpoint=ep, bucket_seconds=step_sec)
        )
    return result


def compute_summary(
    buckets: list[PingHistoryBucket],
    *,
    prev_median_ping: float | None = None,
    prev_avg_jitter: float | None = None,
) -> PingHistorySummary:
    """Compute overall KPI summary metrics across a list of buckets."""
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


def write_buckets_csv(output_path: Path, buckets: list[PingHistoryBucket]) -> int:
    """Write ping history buckets to a UTF-8 semicolon-delimited CSV file. Returns row count."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8-sig", newline="") as fh:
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
                "network_mode",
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
                    b.network_mode,
                ]
            )
    return len(buckets)


def write_events_csv(output_path: Path, events: list[HealthEvent], now_ts: int) -> int:
    """Write health events to a UTF-8 semicolon-delimited CSV file. Returns row count."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8-sig", newline="") as fh:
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
                "network_mode",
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
                    ev.duration_seconds(now_ts),
                    ev.status,
                    ev.short_tag,
                    ev.reason,
                    "" if ev.lan_ok is None else ev.lan_ok,
                    "" if ev.ipv4_ok is None else ev.ipv4_ok,
                    "" if ev.ipv6_ok is None else ev.ipv6_ok,
                    "" if ev.dns_ok is None else ev.dns_ok,
                    ev.network_mode,
                ]
            )
    return len(events)
