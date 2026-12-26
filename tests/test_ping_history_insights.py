"""Unit and offscreen Qt tests for ping_history_insights and PingHistoryInsightsWidget."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from src.api.ping_history import PingHistoryStore
from src.api.ping_history_insights import compute_ping_insights
from src.api.ping_history_models import (
    HealthChronicleSummary,
    HourlyProfileEntry,
    PingHistoryBucket,
    PingHistorySummary,
)
from src.config import AppConfig
from src.ui.health_dialog import InternetHealthDialog
from src.ui.ping_history_insights_view import PingHistoryInsightsWidget

_app = QApplication.instance() or QApplication(sys.argv)


def _make_bucket(
    ts: int,
    ping_med: float,
    *,
    jitter: float = 1.0,
    loss: int = 0,
    samples: int = 60,
    util: float = 10.0,
    lan: float | None = 1.5,
    dns: float | None = 15.0,
    dns_fail: int = 0,
    mode: str = "local",
    bucket_seconds: int = 60,
) -> PingHistoryBucket:
    return PingHistoryBucket(
        bucket_ts=ts,
        endpoint="1.1.1.1",
        sample_count=samples,
        loss_count=loss,
        ping_min=max(1.0, ping_med - 1.5),
        ping_median=ping_med,
        ping_p95=ping_med + 3.0,
        ping_max=ping_med + 5.0,
        jitter_avg=jitter,
        jitter_p95=jitter * 1.5,
        jitter_max=jitter * 2.0,
        idle_samples=samples if util < 40.0 else 0,
        idle_ping_median=ping_med if util < 40.0 else None,
        idle_jitter_avg=jitter if util < 40.0 else None,
        avg_util_pct=util,
        bucket_seconds=bucket_seconds,
        lan_ping_median=lan,
        dns_median=dns,
        dns_p95=(dns + 5.0) if dns is not None else None,
        dns_fail_count=dns_fail,
        network_mode=mode,
    )


class TestPingHistoryInsights(unittest.TestCase):
    """Test quality score, robust baseline, anomaly detection, and network comparisons."""

    def test_insufficient_data_returns_safe_default(self) -> None:
        base_ts = 1_700_000_000
        buckets = [_make_bucket(base_ts + i * 60, 14.0) for i in range(4)]
        report = compute_ping_insights(
            buckets,
            PingHistorySummary(median_ping_ms=14.0, p95_ping_ms=17.0, avg_jitter_ms=1.0),
            [],
            HealthChronicleSummary(),
        )
        self.assertFalse(report.has_enough_data)
        self.assertEqual(report.grade, "–")
        self.assertEqual(len(report.anomaly_windows), 0)

    def test_stable_line_gets_high_grade_without_anomalies(self) -> None:
        base_ts = 1_700_000_000
        buckets = [_make_bucket(base_ts + i * 60, 12.0 + (i % 3) * 0.5) for i in range(20)]
        summary = PingHistorySummary(
            median_ping_ms=12.5,
            p95_ping_ms=15.5,
            min_ping_ms=10.5,
            max_ping_ms=18.0,
            avg_jitter_ms=1.2,
            loss_pct=0.0,
            total_samples=1200,
        )
        events_summary = HealthChronicleSummary(uptime_pct=100.0, monitored_sec=1200)
        report = compute_ping_insights(buckets, summary, [], events_summary)

        self.assertTrue(report.has_enough_data)
        self.assertIn(report.grade, ("A+", "A"))
        self.assertGreaterEqual(report.overall_score, 90)
        self.assertEqual(len(report.anomaly_timestamps), 0)
        self.assertEqual(len(report.anomaly_windows), 0)
        self.assertTrue(any(item.severity == "ok" for item in report.insights))

    def test_detects_isp_and_lan_anomaly_windows(self) -> None:
        base_ts = 1_700_000_000
        buckets = [_make_bucket(base_ts + i * 60, 15.0, lan=1.5) for i in range(20)]
        # ISP spike: WAN high, LAN normal
        buckets.append(_make_bucket(base_ts + 20 * 60, 65.0, lan=2.0))
        buckets.append(_make_bucket(base_ts + 21 * 60, 60.0, lan=1.8))
        # LAN spike: both WAN and LAN high (separated by > 10 min)
        buckets.append(_make_bucket(base_ts + 40 * 60, 55.0, lan=42.0))

        summary = PingHistorySummary(
            median_ping_ms=15.0,
            p95_ping_ms=55.0,
            avg_jitter_ms=2.5,
            loss_pct=0.0,
        )
        report = compute_ping_insights(buckets, summary, [], HealthChronicleSummary())

        self.assertTrue(report.has_enough_data)
        self.assertEqual(len(report.anomaly_timestamps), 3)
        self.assertEqual(len(report.anomaly_windows), 2)
        self.assertFalse(report.anomaly_windows[0].likely_lan)  # 65 ms peak (ISP)
        self.assertTrue(report.anomaly_windows[1].likely_lan)   # 55 ms peak (LAN)
        self.assertTrue(any("Gemischte" in item.title for item in report.insights))

    def test_detects_bufferbloat_under_load(self) -> None:
        base_ts = 1_700_000_000
        buckets = [_make_bucket(base_ts + i * 60, 14.0, util=12.0) for i in range(10)]
        buckets += [_make_bucket(base_ts + (10 + i) * 60, 48.0, util=75.0) for i in range(5)]
        summary = PingHistorySummary(median_ping_ms=15.0, p95_ping_ms=51.0, avg_jitter_ms=3.0)
        report = compute_ping_insights(buckets, summary, [], HealthChronicleSummary())

        bloat = next(s for s in report.sub_scores if s.key == "bufferbloat")
        self.assertLess(bloat.score, 65)
        self.assertTrue(any("Bufferbloat" in item.title for item in report.insights))

    def test_detects_evening_peak_hours(self) -> None:
        base_ts = 1_700_000_000
        buckets = [_make_bucket(base_ts + i * 60, 18.0) for i in range(10)]
        hourly = [
            HourlyProfileEntry(hour=10, median_ping_ms=15.0, avg_jitter_ms=1.0, loss_pct=0.0, bucket_count=5),
            HourlyProfileEntry(hour=14, median_ping_ms=16.0, avg_jitter_ms=1.0, loss_pct=0.0, bucket_count=5),
            HourlyProfileEntry(hour=19, median_ping_ms=31.0, avg_jitter_ms=2.5, loss_pct=0.0, bucket_count=5),
            HourlyProfileEntry(hour=21, median_ping_ms=33.0, avg_jitter_ms=3.0, loss_pct=0.0, bucket_count=5),
        ]
        summary = PingHistorySummary(median_ping_ms=18.0, p95_ping_ms=33.0, avg_jitter_ms=2.0)
        report = compute_ping_insights(buckets, summary, hourly, HealthChronicleSummary())

        self.assertTrue(any("Abend-Stoßzeit" in item.title for item in report.insights))

    def test_network_mode_comparison_and_vpn_overhead(self) -> None:
        base_ts = 1_700_000_000
        local_buckets = [_make_bucket(base_ts + i * 60, 14.0, mode="local") for i in range(6)]
        vpn_buckets = [_make_bucket(base_ts + (10 + i) * 60, 32.0, mode="vpn") for i in range(6)]
        unknown_buckets = [_make_bucket(base_ts + (20 + i) * 60, 20.0, mode="unknown") for i in range(4)]

        all_buckets = local_buckets + vpn_buckets + unknown_buckets
        summary = PingHistorySummary(median_ping_ms=14.0, p95_ping_ms=17.0, avg_jitter_ms=1.0)
        report = compute_ping_insights(
            local_buckets,
            summary,
            [],
            HealthChronicleSummary(),
            all_mode_buckets=all_buckets,
        )

        modes = [c.network_mode for c in report.network_comparisons]
        self.assertEqual(modes, ["local", "vpn"])  # unknown hidden when 2+ known modes exist
        self.assertAlmostEqual(report.vpn_overhead_ms or 0.0, 18.0, places=1)

    def test_offscreen_analysis_tab_and_narrow_width(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            cfg = AppConfig()
            cfg.enable_ping_history = True
            store = PingHistoryStore(db_path=db_path, enabled=True)

            now = (int(time.time()) // 60) * 60
            for m in range(12):
                ping = 62.0 if m == 8 else 14.0
                mode = "vpn" if m >= 9 else "local"
                for s in range(5):
                    store.record_sample(
                        ping,
                        1.5,
                        ping_lost=False,
                        line_utilization=0.15 if m < 6 else 0.65,
                        endpoint="1.1.1.1",
                        lan_ping_ms=1.8 if mode == "local" else 30.0,
                        dns_ms=18.0,
                        dns_ok=True,
                        network_mode=mode,
                        now_ts=now - (15 - m) * 60 + s,
                    )
            store.flush(min_samples=1)

            dlg = InternetHealthDialog(cfg, ping_history=store, initial_tab=InternetHealthDialog.TAB_HISTORY)
            try:
                with patch.object(cfg, "save"):
                    dlg.resize(620, 560)
                    dlg.show()
                    _app.processEvents()

                    # Paint chart with normal band & anomaly ring
                    dlg.history_tab.graph_widget.repaint()

                    # Switch to Analysis subview
                    dlg.history_tab.btn_view_analysis.click()
                    _app.processEvents()
                    self.assertEqual(dlg.history_tab.view_stack.currentIndex(), 2)
                    self.assertIsInstance(dlg.history_tab.insights_widget, PingHistoryInsightsWidget)
                    self.assertIn("Leitungs-Score:", dlg.history_tab.insights_widget.lbl_score_title.text())
                    self.assertNotEqual(dlg.history_tab.insights_widget.lbl_grade_badge.text(), "–")
                    self.assertLessEqual(dlg.history_tab.minimumSizeHint().width(), 460)

                    dlg.close()
            finally:
                dlg.history_tab.set_active(False)
                dlg.deleteLater()
                _app.processEvents()
                store.close()


if __name__ == "__main__":
    unittest.main()
