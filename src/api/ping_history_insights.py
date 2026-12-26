"""Pure offline analytics for long-term Ping quality scoring, anomaly detection, and mode comparison."""

from __future__ import annotations

from dataclasses import dataclass, field

from src.api.ping_history_analytics import _median, _percentile
from src.api.ping_history_models import (
    IDLE_UTIL_MAX,
    NETWORK_MODE_LOCAL,
    NETWORK_MODE_REMOTE,
    NETWORK_MODE_UNKNOWN,
    NETWORK_MODE_VPN,
    HealthChronicleSummary,
    HourlyProfileEntry,
    PingHistoryBucket,
    PingHistorySummary,
    format_network_mode,
)

_MIN_BUCKETS_FOR_ANALYSIS = 5
_IDLE_UTIL_PCT_MAX = IDLE_UTIL_MAX * 100.0
_NETWORK_MODE_SORT_ORDER: tuple[str, ...] = (
    NETWORK_MODE_LOCAL,
    NETWORK_MODE_REMOTE,
    NETWORK_MODE_VPN,
    NETWORK_MODE_UNKNOWN,
)


@dataclass(frozen=True)
class SubScore:
    """Single scored dimension contributing to the overall line quality grade."""

    key: str
    label: str
    score: int
    detail: str
    status_color: str


@dataclass(frozen=True)
class BaselineStats:
    """Robust baseline distribution computed from historical ping medians."""

    median_ms: float | None = None
    p10_ms: float | None = None
    p90_ms: float | None = None
    mad_ms: float | None = None
    upper_anomaly_ms: float | None = None
    sample_buckets: int = 0


@dataclass(frozen=True)
class AnomalyWindow:
    """Contiguous interval where ping significantly exceeded the personal baseline."""

    start_ts: int
    end_ts: int
    peak_ms: float
    baseline_ms: float
    ratio: float
    bucket_count: int
    likely_lan: bool = False


@dataclass(frozen=True)
class InsightItem:
    """Human-readable diagnostic observation derived from long-term statistics."""

    severity: str  # "ok" | "info" | "warn" | "crit"
    title: str
    detail: str


@dataclass(frozen=True)
class NetworkModeComparison:
    """Aggregated quality snapshot for one network context (local, remote, vpn)."""

    network_mode: str
    label: str
    bucket_count: int
    median_ping_ms: float | None
    p95_ping_ms: float | None
    avg_jitter_ms: float | None
    loss_pct: float
    dns_median_ms: float | None


@dataclass(frozen=True)
class PingHistoryInsightsReport:
    """Complete offline analysis report rendered by the Analyse tab and graph overlay."""

    has_enough_data: bool = False
    overall_score: int = 0
    grade: str = "–"
    grade_color: str = "#94A3B8"
    verdict: str = "Noch zu wenige Messwerte für eine belastbare Analyse."
    sub_scores: list[SubScore] = field(default_factory=list)
    baseline: BaselineStats = field(default_factory=BaselineStats)
    anomaly_timestamps: frozenset[int] = field(default_factory=frozenset)
    anomaly_windows: list[AnomalyWindow] = field(default_factory=list)
    insights: list[InsightItem] = field(default_factory=list)
    network_comparisons: list[NetworkModeComparison] = field(default_factory=list)
    vpn_overhead_ms: float | None = None


def _fmt_num(val: float, decimals: int = 1) -> str:
    return f"{val:.{decimals}f}".replace(".", ",")


def _score_color(score: int) -> str:
    if score >= 85:
        return "#00E676"
    if score >= 70:
        return "#38BDF8"
    if score >= 52:
        return "#FFAB00"
    return "#FF5252"


def _grade_for_score(score: int) -> tuple[str, str, str]:
    if score >= 93:
        return "A+", "#00E676", "Hervorragende Leitung – ideal für Gaming, Calls und Echtzeit."
    if score >= 85:
        return "A", "#00E676", "Sehr gute, stabile Leitung ohne nennenswerte Schwächen."
    if score >= 75:
        return "B", "#38BDF8", "Gute Alltagsqualität mit leichten Schwankungen unter Last."
    if score >= 62:
        return "C", "#FFAB00", "Solide, aber spürbare Spitzen bei Latenz, Jitter oder Last."
    if score >= 48:
        return "D", "#FF7043", "Auffällig unruhig – regelmäßige Einschränkungen möglich."
    return "F", "#FF5252", "Deutliche Leitungsprobleme im ausgewählten Zeitraum."


def _piecewise_score(value: float, points: tuple[tuple[float, float], ...]) -> int:
    """Linearly interpolate a 0..100 score from sorted (value, score) control points."""
    if value <= points[0][0]:
        return int(round(max(0.0, min(100.0, points[0][1]))))
    if value >= points[-1][0]:
        return int(round(max(0.0, min(100.0, points[-1][1]))))
    for i in range(len(points) - 1):
        x0, y0 = points[i]
        x1, y1 = points[i + 1]
        if x0 <= value <= x1:
            if x1 == x0:
                return int(round(y0))
            frac = (value - x0) / (x1 - x0)
            return int(round(max(0.0, min(100.0, y0 + frac * (y1 - y0)))))
    return int(round(points[-1][1]))


def _compute_baseline(buckets: list[PingHistoryBucket]) -> BaselineStats:
    vals = sorted(float(b.ping_median) for b in buckets if b.ping_median is not None)
    if not vals:
        return BaselineStats()
    med = _median(vals)
    p10 = _percentile(vals, 0.10)
    p90 = _percentile(vals, 0.90)
    abs_devs = sorted(abs(v - med) for v in vals)
    mad = _median(abs_devs)
    upper = max(med + max(8.0, 3.5 * mad), med * 1.45)
    return BaselineStats(
        median_ms=med,
        p10_ms=p10,
        p90_ms=p90,
        mad_ms=mad,
        upper_anomaly_ms=upper,
        sample_buckets=len(vals),
    )


def _detect_anomalies(
    buckets: list[PingHistoryBucket],
    baseline: BaselineStats,
) -> tuple[frozenset[int], list[AnomalyWindow]]:
    if baseline.median_ms is None or baseline.upper_anomaly_ms is None:
        return frozenset(), []

    lan_vals = sorted(float(b.lan_ping_median) for b in buckets if b.lan_ping_median is not None)
    normal_lan_med = _median(lan_vals) if len(lan_vals) >= 3 else None

    flagged: list[PingHistoryBucket] = [
        b
        for b in buckets
        if b.ping_median is not None and float(b.ping_median) > baseline.upper_anomaly_ms
    ]
    anomaly_ts = frozenset(b.bucket_ts for b in flagged)
    if not flagged:
        return anomaly_ts, []

    groups: list[list[PingHistoryBucket]] = [[flagged[0]]]
    for b in flagged[1:]:
        prev = groups[-1][-1]
        gap_limit = max(600, max(prev.bucket_seconds, b.bucket_seconds) * 3)
        if (b.bucket_ts - prev.bucket_ts) <= gap_limit:
            groups[-1].append(b)
        else:
            groups.append([b])

    windows: list[AnomalyWindow] = []
    base_med = max(0.5, float(baseline.median_ms))
    for grp in groups:
        peak = max(float(b.ping_median) for b in grp if b.ping_median is not None)
        end_ts = grp[-1].bucket_ts + max(60, grp[-1].bucket_seconds)
        likely_lan = False
        if normal_lan_med is not None:
            wan_delta = peak - base_med
            lan_peaks = [float(b.lan_ping_median) for b in grp if b.lan_ping_median is not None]
            if lan_peaks and wan_delta > 0:
                lan_delta = max(lan_peaks) - normal_lan_med
                if lan_delta >= 8.0 and lan_delta >= (0.5 * wan_delta):
                    likely_lan = True
        windows.append(
            AnomalyWindow(
                start_ts=grp[0].bucket_ts,
                end_ts=end_ts,
                peak_ms=peak,
                baseline_ms=base_med,
                ratio=peak / base_med,
                bucket_count=len(grp),
                likely_lan=likely_lan,
            )
        )

    windows.sort(key=lambda w: (w.peak_ms - w.baseline_ms), reverse=True)
    return anomaly_ts, windows[:5]


def _compute_bufferbloat_delta(
    buckets: list[PingHistoryBucket],
) -> tuple[float | None, float | None, float | None, int]:
    """Return (idle_med, load_med, delta_ms, load_bucket_count)."""
    idle_vals = sorted(
        float(b.idle_ping_median if b.idle_ping_median is not None else b.ping_median)
        for b in buckets
        if b.avg_util_pct < _IDLE_UTIL_PCT_MAX
        and (b.idle_ping_median is not None or b.ping_median is not None)
    )
    load_vals = sorted(
        float(b.ping_median)
        for b in buckets
        if b.avg_util_pct >= _IDLE_UTIL_PCT_MAX and b.ping_median is not None
    )
    idle_med = _median(idle_vals) if idle_vals else None
    load_med = _median(load_vals) if len(load_vals) >= 3 else None
    if idle_med is not None and load_med is not None:
        return idle_med, load_med, (load_med - idle_med), len(load_vals)
    return idle_med, load_med, None, len(load_vals)


def _compute_network_comparisons(
    all_mode_buckets: list[PingHistoryBucket],
) -> tuple[list[NetworkModeComparison], float | None]:
    grouped: dict[str, list[PingHistoryBucket]] = {}
    for b in all_mode_buckets:
        mode = b.network_mode or NETWORK_MODE_UNKNOWN
        grouped.setdefault(mode, []).append(b)

    known_modes_with_data = [
        m for m, rows in grouped.items() if m != NETWORK_MODE_UNKNOWN and len(rows) >= 3
    ]
    hide_unknown = len(known_modes_with_data) >= 2

    comparisons: list[NetworkModeComparison] = []
    for mode in _NETWORK_MODE_SORT_ORDER:
        if mode == NETWORK_MODE_UNKNOWN and hide_unknown:
            continue
        rows = grouped.get(mode, [])
        if len(rows) < 3:
            continue
        pings = sorted(float(r.ping_median) for r in rows if r.ping_median is not None)
        p95s = sorted(float(r.ping_p95) for r in rows if r.ping_p95 is not None)
        jitters = [float(r.jitter_avg) for r in rows if r.jitter_avg is not None]
        dns_vals = sorted(float(r.dns_median) for r in rows if r.dns_median is not None)
        total_samples = sum(r.sample_count for r in rows)
        total_losses = sum(r.loss_count for r in rows)
        loss_pct = (total_losses / total_samples * 100.0) if total_samples > 0 else 0.0
        comparisons.append(
            NetworkModeComparison(
                network_mode=mode,
                label=format_network_mode(mode),
                bucket_count=len(rows),
                median_ping_ms=_median(pings) if pings else None,
                p95_ping_ms=_percentile(p95s, 0.90) if p95s else None,
                avg_jitter_ms=(sum(jitters) / len(jitters)) if jitters else None,
                loss_pct=loss_pct,
                dns_median_ms=_median(dns_vals) if dns_vals else None,
            )
        )

    local_cmp = next((c for c in comparisons if c.network_mode == NETWORK_MODE_LOCAL), None)
    vpn_cmp = next((c for c in comparisons if c.network_mode == NETWORK_MODE_VPN), None)
    vpn_overhead: float | None = None
    if (
        local_cmp is not None
        and vpn_cmp is not None
        and local_cmp.median_ping_ms is not None
        and vpn_cmp.median_ping_ms is not None
    ):
        vpn_overhead = vpn_cmp.median_ping_ms - local_cmp.median_ping_ms
    return comparisons, vpn_overhead


def compute_ping_insights(
    buckets: list[PingHistoryBucket],
    summary: PingHistorySummary,
    hourly_profile: list[HourlyProfileEntry],
    events_summary: HealthChronicleSummary,
    *,
    all_mode_buckets: list[PingHistoryBucket] | None = None,
) -> PingHistoryInsightsReport:
    """Evaluate long-term ping data into a quality score, baseline, anomalies, and insights."""
    valid_ping_buckets = [b for b in buckets if b.ping_median is not None]
    source_for_modes = all_mode_buckets if all_mode_buckets is not None else buckets
    comparisons, vpn_overhead = _compute_network_comparisons(source_for_modes)

    if len(valid_ping_buckets) < _MIN_BUCKETS_FOR_ANALYSIS:
        return PingHistoryInsightsReport(
            has_enough_data=False,
            network_comparisons=comparisons,
            vpn_overhead_ms=vpn_overhead,
        )

    baseline = _compute_baseline(buckets)
    anomaly_ts, anomaly_windows = _detect_anomalies(buckets, baseline)
    idle_med, load_med, bloat_delta, load_count = _compute_bufferbloat_delta(buckets)

    # 1. Latency & Gaming (30 %)
    ref_ping = idle_med if idle_med is not None else (
        summary.median_ping_ms if summary.median_ping_ms is not None else baseline.median_ms
    )
    if ref_ping is not None:
        lat_score = _piecewise_score(
            ref_ping,
            ((15.0, 100.0), (25.0, 88.0), (40.0, 72.0), (60.0, 52.0), (100.0, 25.0), (150.0, 5.0)),
        )
        lat_detail = f"Ruhelast {_fmt_num(ref_ping)} ms" if idle_med is not None else f"Median {_fmt_num(ref_ping)} ms"
    else:
        lat_score = 50
        lat_detail = "Keine Ping-Daten"

    # 2. Stability & Video-Calls (30 %): 60 % Jitter + 40 % p95-Spread
    avg_jit = summary.avg_jitter_ms if summary.avg_jitter_ms is not None else 0.0
    jit_part = _piecewise_score(
        avg_jit,
        ((2.0, 100.0), (5.0, 85.0), (10.0, 65.0), (20.0, 35.0), (40.0, 5.0)),
    )
    if summary.p95_ping_ms is not None and summary.median_ping_ms is not None:
        spread = max(0.0, summary.p95_ping_ms - summary.median_ping_ms)
        spread_part = _piecewise_score(
            spread,
            ((5.0, 100.0), (15.0, 82.0), (30.0, 60.0), (60.0, 30.0), (100.0, 5.0)),
        )
        stab_detail = f"Jitter {_fmt_num(avg_jit)} ms • Spread +{_fmt_num(spread)} ms"
    else:
        spread_part = jit_part
        stab_detail = f"Ø Jitter {_fmt_num(avg_jit)} ms"
    stab_score = int(round(0.6 * jit_part + 0.4 * spread_part))

    # 3. Packet Loss & Uptime (25 %)
    loss_score = _piecewise_score(
        summary.loss_pct,
        ((0.0, 100.0), (0.1, 92.0), (0.5, 75.0), (1.5, 45.0), (5.0, 5.0)),
    )
    uptime_penalty = 0.0
    if events_summary.monitored_sec > 0:
        uptime_penalty = min(40.0, max(0.0, (100.0 - events_summary.uptime_pct) * 8.0))
    rel_score = int(round(max(0.0, min(100.0, loss_score - uptime_penalty))))
    rel_detail = (
        f"Verlust {_fmt_num(summary.loss_pct, 2)} % • Uptime {_fmt_num(events_summary.uptime_pct, 2)} %"
        if events_summary.monitored_sec > 0
        else f"Paketverlust {_fmt_num(summary.loss_pct, 2)} %"
    )

    # 4. Bufferbloat (15 %)
    if bloat_delta is not None:
        eff_delta = max(0.0, bloat_delta)
        bloat_score = _piecewise_score(
            eff_delta,
            ((5.0, 100.0), (15.0, 82.0), (30.0, 60.0), (60.0, 30.0), (100.0, 5.0)),
        )
        sign = "+" if bloat_delta >= 0 else ""
        bloat_detail = f"{sign}{_fmt_num(bloat_delta)} ms unter Last ({load_count} Min)"
    else:
        bloat_score = 90
        bloat_detail = "Keine Last-Phasen (≥ 40 %) im Zeitraum"

    overall_score = int(
        round(0.30 * lat_score + 0.30 * stab_score + 0.25 * rel_score + 0.15 * bloat_score)
    )
    grade, grade_color, verdict = _grade_for_score(overall_score)

    sub_scores = [
        SubScore("latency", "Latenz & Gaming", lat_score, lat_detail, _score_color(lat_score)),
        SubScore("stability", "Stabilität & Calls", stab_score, stab_detail, _score_color(stab_score)),
        SubScore("reliability", "Verlust & Uptime", rel_score, rel_detail, _score_color(rel_score)),
        SubScore("bufferbloat", "Bufferbloat", bloat_score, bloat_detail, _score_color(bloat_score)),
    ]

    insights: list[InsightItem] = []

    # Evening / peak-hour check (18-23 vs 06-17)
    evening_vals = [
        float(h.median_ping_ms)
        for h in hourly_profile
        if 18 <= h.hour <= 23 and h.median_ping_ms is not None
    ]
    day_vals = [
        float(h.median_ping_ms)
        for h in hourly_profile
        if 6 <= h.hour <= 17 and h.median_ping_ms is not None
    ]
    if len(evening_vals) >= 2 and len(day_vals) >= 2:
        eve_med = _median(sorted(evening_vals))
        day_med = _median(sorted(day_vals))
        peak_diff = eve_med - day_med
        if peak_diff >= 8.0 and (day_med <= 0 or peak_diff / day_med >= 0.20):
            insights.append(
                InsightItem(
                    "warn",
                    "Abend-Stoßzeit erkennbar",
                    f"Zwischen 18–23 Uhr liegt der Median-Ping bei {_fmt_num(eve_med)} ms "
                    f"(+{_fmt_num(peak_diff)} ms gegenüber tagsüber {_fmt_num(day_med)} ms) – "
                    "möglicher Hinweis auf Auslastung im Provider-Segment.",
                )
            )
        elif peak_diff <= 2.5:
            insights.append(
                InsightItem(
                    "ok",
                    "Keine Abend-Überlastung",
                    f"Der Ping bleibt abends ({_fmt_num(eve_med)} ms) praktisch identisch zu tagsüber "
                    f"({_fmt_num(day_med)} ms).",
                )
            )

    # Bufferbloat insight
    if bloat_delta is not None:
        if bloat_delta >= 25.0:
            insights.append(
                InsightItem(
                    "warn",
                    "Deutlicher Bufferbloat unter Last",
                    f"Bei ≥ 40 % Auslastung steigt der Ping um +{_fmt_num(bloat_delta)} ms "
                    f"({_fmt_num(idle_med or 0.0)} → {_fmt_num(load_med or 0.0)} ms). "
                    "Ein Router-QoS/SQM-Limit kann das spürbar glätten.",
                )
            )
        elif bloat_delta >= 12.0:
            insights.append(
                InsightItem(
                    "info",
                    "Moderater Bufferbloat unter Last",
                    f"Unter Last steigt der Ping um +{_fmt_num(bloat_delta)} ms "
                    f"({_fmt_num(idle_med or 0.0)} → {_fmt_num(load_med or 0.0)} ms).",
                )
            )

    # Anomaly / LAN vs ISP insight
    if anomaly_windows:
        lan_count = sum(1 for w in anomaly_windows if w.likely_lan)
        if lan_count == len(anomaly_windows):
            insights.append(
                InsightItem(
                    "warn",
                    "Ausreißer wahrscheinlich im Heimnetz",
                    f"Alle {len(anomaly_windows)} Top-Spitzen zeigten gleichzeitig einen erhöhten "
                    "Gateway-/LAN-Ping (z. B. WLAN-Störung oder Router-Last).",
                )
            )
        elif lan_count > 0:
            insights.append(
                InsightItem(
                    "info",
                    "Gemischte Ausreißer-Ursachen",
                    f"Bei {lan_count} von {len(anomaly_windows)} Top-Spitzen war auch der LAN-Ping erhöht, "
                    "die übrigen entstanden vermutlich hinter dem Router (ISP/Strecke).",
                )
            )
        else:
            insights.append(
                InsightItem(
                    "warn",
                    f"{len(anomaly_ts)} auffällige Mess-Buckets erkannt",
                    "Der LAN-Ping blieb in den Top-Spitzen unauffällig – die Abweichungen entstanden "
                    "vermutlich außerhalb des Heimnetzes (ISP oder Zielserver).",
                )
            )

    # Previous period trend
    if summary.median_ping_ms is not None and summary.prev_median_ping_ms is not None:
        trend = summary.median_ping_ms - summary.prev_median_ping_ms
        if trend >= 5.0:
            insights.append(
                InsightItem(
                    "warn",
                    "Latenz leicht verschlechtert",
                    f"Der Median-Ping liegt +{_fmt_num(trend)} ms über der Vorperiode "
                    f"({_fmt_num(summary.prev_median_ping_ms)} → {_fmt_num(summary.median_ping_ms)} ms).",
                )
            )
        elif trend <= -5.0:
            insights.append(
                InsightItem(
                    "ok",
                    "Latenz verbessert",
                    f"Der Median-Ping ist {_fmt_num(abs(trend))} ms schneller als in der Vorperiode "
                    f"({_fmt_num(summary.prev_median_ping_ms)} → {_fmt_num(summary.median_ping_ms)} ms).",
                )
            )

    # DNS health insight
    dns_vals = sorted(float(b.dns_median) for b in buckets if b.dns_median is not None)
    dns_fails = sum(b.dns_fail_count for b in buckets)
    if dns_fails >= 3:
        insights.append(
            InsightItem(
                "crit",
                "Wiederholte DNS-Fehler",
                f"Im Zeitraum wurden {dns_fails} fehlgeschlagene DNS-Abfragen aufgezeichnet.",
            )
        )
    elif dns_vals:
        dns_med = _median(dns_vals)
        if dns_med >= 80.0:
            insights.append(
                InsightItem(
                    "warn",
                    "Erhöhte DNS-Antwortzeit",
                    f"Der DNS-Median liegt bei {_fmt_num(dns_med)} ms – ein schnellerer Resolver "
                    "kann Seitenaufbau spürbar beschleunigen.",
                )
            )

    # Positive fallback when no warnings/crits exist
    if not any(item.severity in ("warn", "crit") for item in insights):
        insights.insert(
            0,
            InsightItem(
                "ok",
                "Keine Auffälligkeiten im Zeitraum",
                "Die Verbindung verläuft stabil innerhalb deines persönlichen Normalbereichs.",
            ),
        )

    return PingHistoryInsightsReport(
        has_enough_data=True,
        overall_score=overall_score,
        grade=grade,
        grade_color=grade_color,
        verdict=verdict,
        sub_scores=sub_scores,
        baseline=baseline,
        anomaly_timestamps=anomaly_ts,
        anomaly_windows=anomaly_windows,
        insights=insights,
        network_comparisons=comparisons,
        vpn_overhead_ms=vpn_overhead,
    )
