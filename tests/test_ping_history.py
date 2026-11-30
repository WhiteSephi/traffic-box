"""Unit tests for PingHistoryStore (SQLite persistence, rollup, pruning, and analytics)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import time
import unittest

from src.api.ping_history import DETAIL_RETENTION_DAYS, PingHistoryStore


class TestPingHistoryStore(unittest.TestCase):
    """Verify strict opt-in DB creation, aggregation, rollup, pruning, and queries."""

    def test_lazy_init_does_not_create_db_when_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            store = PingHistoryStore(db_path=db_path, enabled=False)
            store.record_sample(12.0, 1.5, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=1_700_000_000)
            store.flush(min_samples=1)
            self.assertFalse(db_path.exists())
            self.assertFalse(store.db_exists())
            buckets, summary = store.query_range(24, now_ts=1_700_000_100)
            self.assertEqual(buckets, [])
            self.assertEqual(summary.total_samples, 0)
            store.close()
            self.assertFalse(db_path.exists())

    def test_aggregation_idle_split_and_total_loss_handling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            store = PingHistoryStore(db_path=db_path, enabled=True, retention_days=730)
            now = int(time.time())
            base_ts = ((now - 300) // 60) * 60  # aligned inside one minute

            # Minute 1: mix of idle (<0.40) and loaded (>=0.40) samples
            for i in range(5):
                store.record_sample(10.0 + i, 1.0, ping_lost=False, line_utilization=0.15, endpoint="1.1.1.1", now_ts=base_ts + i)
            for i in range(5, 10):
                store.record_sample(80.0 + i, 12.0, ping_lost=False, line_utilization=0.90, endpoint="1.1.1.1", now_ts=base_ts + i)

            # Minute 2: 100% packet loss (must store NULL latencies, never 0.0)
            m2_ts = base_ts + 60
            for i in range(6):
                store.record_sample(None, 0.0, ping_lost=True, line_utilization=0.10, endpoint="1.1.1.1", now_ts=m2_ts + i)

            store.flush(min_samples=1)
            store.close()

            # Re-open in new store instance to verify persistence
            store2 = PingHistoryStore(db_path=db_path, enabled=True, retention_days=730)
            try:
                all_buckets, summary_all = store2.query_range(24, idle_only=False, now_ts=m2_ts + 120)
                self.assertEqual(len(all_buckets), 2)
                self.assertEqual(summary_all.total_samples, 16)
                self.assertEqual(summary_all.total_losses, 6)

                b1, b2 = all_buckets[0], all_buckets[1]
                self.assertEqual(b1.ping_min, 10.0)
                self.assertEqual(b1.ping_max, 89.0)
                self.assertEqual(b1.idle_samples, 5)
                self.assertEqual(b1.idle_ping_median, 12.0)

                self.assertIsNone(b2.ping_median)
                self.assertIsNone(b2.jitter_avg)
                self.assertEqual(b2.loss_pct, 100.0)

                idle_buckets, summary_idle = store2.query_range(24, idle_only=True, now_ts=m2_ts + 120)
                self.assertEqual(idle_buckets[0].ping_median, 12.0)
                self.assertEqual(summary_idle.median_ping_ms, 12.0)
            finally:
                store2.close()

    def test_pause_and_resume_preserves_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            store = PingHistoryStore(db_path=db_path, enabled=True)
            try:
                t0 = ((int(time.time()) - 600) // 60) * 60
                for i in range(6):
                    store.record_sample(14.0, 1.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=t0 + i)

                # Pause recording
                store.configure(enabled=False, retention_days=730)
                self.assertTrue(db_path.exists())
                # Samples during pause are ignored
                for i in range(6):
                    store.record_sample(99.0, 20.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=t0 + 120 + i)

                # Resume recording later
                store.configure(enabled=True, retention_days=730)
                for i in range(6):
                    store.record_sample(16.0, 2.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=t0 + 300 + i)
                store.flush(min_samples=1)

                buckets, _ = store.query_range(24, now_ts=t0 + 360)
                self.assertEqual(len(buckets), 2)
                self.assertEqual(buckets[0].ping_median, 14.0)
                self.assertEqual(buckets[1].ping_median, 16.0)
            finally:
                store.close()

    def test_two_tier_rollup_and_unlimited_vs_bounded_retention(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            now = int(time.time())
            old_40d = now - (40 * 86400)
            very_old_400d = now - (400 * 86400)
            recent_1h = now - 3600

            store = PingHistoryStore(db_path=db_path, enabled=True, retention_days=0)
            try:
                for ts_base, val in ((very_old_400d, 22.0), (old_40d, 18.0), (recent_1h, 12.0)):
                    for i in range(6):
                        store.record_sample(val, 1.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=ts_base + i)
                store.flush(min_samples=1)

                # Rollup with unlimited retention (0): old minute buckets move to hourly_stats and survive > 1 year
                store.rollup_and_prune(now_ts=now)
                all_buckets, summary = store.query_range(None, now_ts=now)
                self.assertEqual(len(all_buckets), 3)
                self.assertEqual(summary.total_samples, 18)

                # Switching retention to 365 days prunes the 400-day-old hourly bucket, keeps 40d and 1h
                store.configure(enabled=True, retention_days=365)
                store.rollup_and_prune(now_ts=now)
                buckets_365, _ = store.query_range(None, now_ts=now)
                self.assertEqual(len(buckets_365), 2)
                self.assertEqual(buckets_365[0].ping_median, 18.0)
                self.assertEqual(buckets_365[1].ping_median, 12.0)

                # Detail table only keeps DETAIL_RETENTION_DAYS (30 days)
                detail_only, _ = store.query_range(24 * DETAIL_RETENTION_DAYS, now_ts=now)
                self.assertEqual(len(detail_only), 1)
                self.assertEqual(detail_only[0].ping_median, 12.0)
            finally:
                store.close()

    def test_hourly_profile_csv_export_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            csv_path = Path(tmp) / "export.csv"
            store = PingHistoryStore(db_path=db_path, enabled=True)
            t0 = 1_700_000_000
            for i in range(6):
                store.record_sample(15.0, 2.0, ping_lost=False, line_utilization=0.2, endpoint="8.8.8.8", now_ts=t0 + i)
            store.flush(min_samples=1)

            profile = store.query_hourly_profile(24, now_ts=t0 + 120)
            self.assertEqual(len(profile), 24)
            self.assertEqual(sum(p.bucket_count for p in profile), 1)
            self.assertEqual(store.list_endpoints(), ["8.8.8.8"])

            rows_written = store.export_csv(csv_path, 24, now_ts=t0 + 120)
            self.assertEqual(rows_written, 1)
            self.assertTrue(csv_path.is_file())
            self.assertIn("8.8.8.8", csv_path.read_text(encoding="utf-8-sig"))

            store.delete_database()
            self.assertFalse(db_path.exists())
            self.assertFalse(store.db_exists())

    def test_pyinstaller_spec_does_not_exclude_sqlite3(self) -> None:
        spec_path = Path(__file__).resolve().parent.parent / "TrafficBox.spec"
        spec_text = spec_path.read_text(encoding="utf-8")
        self.assertNotIn("'sqlite3'", spec_text)
        self.assertNotIn("'_sqlite3'", spec_text)
