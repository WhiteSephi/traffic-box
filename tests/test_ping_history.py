"""Unit tests for PingHistoryStore (SQLite persistence, rollup, pruning, and analytics)."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from src.api.network_context import (
    NETWORK_MODE_LOCAL,
    NETWORK_MODE_REMOTE,
    NETWORK_MODE_VPN,
    classify_network_mode,
    has_active_vpn_interface,
)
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
            now = (int(time.time()) // 60) * 60 + 10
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
            t0 = ((int(time.time()) - 120) // 60) * 60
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

    def test_schema_migration_and_lan_dns_rollup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            # Create legacy v1.2.1 database without lan/dns columns or health_events table
            conn = sqlite3.connect(str(db_path))
            conn.execute(
                """
                CREATE TABLE ping_minute_stats (
                    bucket_ts INTEGER NOT NULL, endpoint TEXT NOT NULL,
                    sample_count INTEGER NOT NULL, loss_count INTEGER NOT NULL,
                    ping_min REAL, ping_median REAL, ping_p95 REAL, ping_max REAL,
                    jitter_avg REAL, jitter_p95 REAL, jitter_max REAL,
                    idle_samples INTEGER NOT NULL DEFAULT 0,
                    idle_ping_median REAL, idle_jitter_avg REAL,
                    avg_util_pct REAL NOT NULL DEFAULT 0.0,
                    PRIMARY KEY (bucket_ts, endpoint)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE ping_hourly_stats (
                    bucket_ts INTEGER NOT NULL, endpoint TEXT NOT NULL,
                    sample_count INTEGER NOT NULL, loss_count INTEGER NOT NULL,
                    ping_min REAL, ping_median REAL, ping_p95 REAL, ping_max REAL,
                    jitter_avg REAL, jitter_p95 REAL, jitter_max REAL,
                    idle_samples INTEGER NOT NULL DEFAULT 0,
                    idle_ping_median REAL, idle_jitter_avg REAL,
                    avg_util_pct REAL NOT NULL DEFAULT 0.0,
                    PRIMARY KEY (bucket_ts, endpoint)
                )
                """
            )
            conn.commit()
            conn.close()

            now = int(time.time())
            old_ts = ((now - 7200) // 60) * 60
            store = PingHistoryStore(db_path=db_path, enabled=True, retention_days=90)
            try:
                for i in range(6):
                    store.record_sample(
                        15.0,
                        1.0,
                        ping_lost=False,
                        line_utilization=0.1,
                        endpoint="1.1.1.1",
                        lan_ping_ms=1.1,
                        dns_ms=18.0 if i < 5 else None,
                        dns_ok=(i < 5),
                        now_ts=old_ts + i,
                    )
                store.flush(min_samples=1)
                store.rollup_and_prune(now_ts=now)

                buckets, _ = store.query_range(None, now_ts=now)
                self.assertEqual(len(buckets), 1)
                self.assertEqual(buckets[0].lan_ping_median, 1.1)
                self.assertEqual(buckets[0].dns_median, 18.0)
                self.assertEqual(buckets[0].dns_fail_count, 1)
            finally:
                store.close()

    def test_health_events_transitions_uptime_and_csv_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            ev_csv = Path(tmp) / "events.csv"
            now = int(time.time())
            base = ((now - 600) // 60) * 60
            store = PingHistoryStore(db_path=db_path, enabled=True, retention_days=90)
            try:
                for i in range(10):
                    store.record_sample(14.0, 1.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=base + i * 60)
                store.flush(min_samples=1)

                # Degraded -> Offline -> Stable
                store.record_health_status("degraded", short_tag="Hoher Ping", reason="Latenz", now_ts=base + 60)
                store.record_health_status("degraded", short_tag="Hoher Ping", reason="Latenz", now_ts=base + 70)
                store.record_health_status("offline", short_tag="Offline", reason="Kein Internet", lan_ok=True, ipv4_ok=False, now_ts=base + 120)
                store.record_health_status("stable", short_tag="Stabil", reason="OK", now_ts=base + 240)

                all_ev, summary_all = store.query_health_events(24, severe_only=False, now_ts=now)
                self.assertEqual(len(all_ev), 2)
                self.assertEqual(summary_all.outage_events, 1)
                self.assertEqual(summary_all.total_downtime_sec, 120)
                self.assertLess(summary_all.uptime_pct, 100.0)

                sev_ev, _ = store.query_health_events(24, severe_only=True, now_ts=now)
                self.assertEqual(len(sev_ev), 1)
                self.assertEqual(sev_ev[0].status, "offline")

                written = store.export_events_csv(ev_csv, 24, now_ts=now)
                self.assertEqual(written, 2)
                self.assertIn("Kein Internet", ev_csv.read_text(encoding="utf-8-sig"))
            finally:
                store.close()

    def test_health_event_flapping_coalesced_and_escalated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            now = int(time.time())
            base = ((now - 600) // 60) * 60
            store = PingHistoryStore(db_path=db_path, enabled=True, retention_days=90)
            try:
                store.record_health_status("degraded", short_tag="Hoher Ping", reason="Latenz", now_ts=base)
                store.record_health_status("degraded", short_tag="DNS langsam", reason="DNS 350 ms", now_ts=base + 6)
                store.record_health_status("degraded", short_tag="Hoher Ping", reason="Latenz", now_ts=base + 12)
                store.record_health_status("degraded", short_tag="Verlust 78%", reason="Paketverlust 78 %", now_ts=base + 18)
                store.record_health_status("degraded", short_tag="Verlust 67%", reason="Paketverlust 67 %", now_ts=base + 24)
                store.record_health_status("stable", now_ts=base + 60)

                events, summary = store.query_health_events(24, now_ts=now)
                self.assertEqual(len(events), 1)
                self.assertEqual(summary.total_events, 1)
                self.assertEqual(events[0].duration_seconds(), 60)
                self.assertEqual(events[0].short_tag, "Verlust 78%")
            finally:
                store.close()

    def test_query_health_events_severe_only_and_uptime_not_truncated_by_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            now = int(time.time())
            base = ((now - 3600) // 60) * 60
            store = PingHistoryStore(db_path=db_path, enabled=True, retention_days=90)
            try:
                for i in range(60):
                    store.record_sample(20.0, 2.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=base + i * 60)
                store.flush(min_samples=1)

                # One older offline outage (180s) followed by 15 newer degraded episodes
                store.record_health_status("offline", short_tag="Offline", reason="Ausfall", now_ts=base + 60)
                store.record_health_status("stable", now_ts=base + 240)
                for i in range(15):
                    t_ev = base + 400 + i * 60
                    store.record_health_status("degraded", short_tag="Hoher Ping", reason="Spitze", now_ts=t_ev)
                    store.record_health_status("stable", now_ts=t_ev + 20)

                # With limit=5, all-events list returns 5, but summary still counts ALL 16 and the older outage!
                ev_all, sum_all = store.query_health_events(24, severe_only=False, limit=5, now_ts=now)
                self.assertEqual(len(ev_all), 5)
                self.assertEqual(sum_all.total_events, 16)
                self.assertEqual(sum_all.outage_events, 1)
                self.assertEqual(sum_all.total_downtime_sec, 180)
                self.assertLess(sum_all.uptime_pct, 100.0)

                # With severe_only=True and limit=5, SQL filter must still return the older offline event
                ev_sev, sum_sev = store.query_health_events(24, severe_only=True, limit=5, now_ts=now)
                self.assertEqual(len(ev_sev), 1)
                self.assertEqual(ev_sev[0].status, "offline")
                self.assertEqual(sum_sev.total_events, 1)
                self.assertEqual(sum_sev.total_downtime_sec, 180)
            finally:
                store.close()

    def test_network_mode_filtering_rollup_and_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            csv_path = Path(tmp) / "history_vpn.csv"
            now = (int(time.time()) // 60) * 60 + 10
            h_old = now - 7200
            store = PingHistoryStore(db_path=db_path, enabled=True, retention_days=90)
            try:
                for i in range(6):
                    store.record_sample(18.0, 1.5, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", lan_ping_ms=2.0, network_mode=NETWORK_MODE_LOCAL, now_ts=h_old + i)
                for i in range(6):
                    store.record_sample(85.0, 15.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", lan_ping_ms=6.0, network_mode=NETWORK_MODE_REMOTE, now_ts=now - 300 + i)
                for i in range(6):
                    store.record_sample(82.0, 8.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", lan_ping_ms=72.0, network_mode=NETWORK_MODE_VPN, now_ts=now - 180 + i)
                store.flush(min_samples=1)

                store.record_health_status("offline", short_tag="Offline", reason="Homespot weg", network_mode=NETWORK_MODE_REMOTE, now_ts=now - 290)
                store.record_health_status("stable", now_ts=now - 260)

                self.assertEqual(store.list_network_modes(), [NETWORK_MODE_LOCAL, NETWORK_MODE_REMOTE, NETWORK_MODE_VPN])

                b_local, s_local = store.query_range(24, network_mode=NETWORK_MODE_LOCAL, now_ts=now)
                self.assertEqual(len(b_local), 1)
                self.assertEqual(s_local.median_ping_ms, 18.0)

                b_vpn, s_vpn = store.query_range(24, network_mode=NETWORK_MODE_VPN, now_ts=now)
                self.assertEqual(len(b_vpn), 1)
                self.assertEqual(s_vpn.median_ping_ms, 82.0)
                self.assertEqual(b_vpn[0].network_mode, NETWORK_MODE_VPN)

                ev_local, _ = store.query_health_events(24, network_mode=NETWORK_MODE_LOCAL, now_ts=now)
                ev_remote, _ = store.query_health_events(24, network_mode=NETWORK_MODE_REMOTE, now_ts=now)
                self.assertEqual(len(ev_local), 0)
                self.assertEqual(len(ev_remote), 1)
                self.assertEqual(ev_remote[0].network_mode, NETWORK_MODE_REMOTE)

                # Rollup preserves network_mode in hourly archive
                store.rollup_and_prune(now_ts=now)
                b_all_local, _ = store.query_range(None, network_mode=NETWORK_MODE_LOCAL, now_ts=now)
                self.assertEqual(len(b_all_local), 1)
                self.assertEqual(b_all_local[0].network_mode, NETWORK_MODE_LOCAL)

                rows_csv = store.export_csv(csv_path, 24, network_mode=NETWORK_MODE_VPN, now_ts=now)
                self.assertEqual(rows_csv, 1)
                csv_text = csv_path.read_text(encoding="utf-8-sig")
                self.assertIn("network_mode", csv_text)
                self.assertIn(";vpn", csv_text)
            finally:
                store.close()

    def test_linux_vpn_interface_detection_and_classification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            net_dir = Path(tmp)
            # Normal Wi-Fi + loopback only -> no VPN
            for name, flags, typ, uev in (
                ("lo", "0x9", "772", "INTERFACE=lo\n"),
                ("wlan0", "0x1003", "1", "DEVTYPE=wlan\nINTERFACE=wlan0\n"),
                ("enp2s0", "0x1002", "1", "INTERFACE=enp2s0\n"),
            ):
                d = net_dir / name
                d.mkdir()
                (d / "flags").write_text(flags, encoding="utf-8")
                (d / "type").write_text(typ, encoding="utf-8")
                (d / "uevent").write_text(uev, encoding="utf-8")
            self.assertFalse(has_active_vpn_interface(sys_net_dir=net_dir))

            # Add custom-named WireGuard interface like "Fritz@Home" (IFF_UP | POINTOPOINT | NOARP)
            wg = net_dir / "Fritz@Home"
            wg.mkdir()
            (wg / "flags").write_text("0x91", encoding="utf-8")
            (wg / "type").write_text("65534", encoding="utf-8")
            (wg / "uevent").write_text("DEVTYPE=wireguard\nINTERFACE=Fritz@Home\n", encoding="utf-8")
            self.assertTrue(has_active_vpn_interface(sys_net_dir=net_dir))

            # Classification matrix
            self.assertEqual(
                classify_network_mode(box_reachable=True, is_local_fallback=False, vpn_active=False),
                NETWORK_MODE_LOCAL,
            )
            self.assertEqual(
                classify_network_mode(
                    box_reachable=True, is_local_fallback=False, vpn_active=False, is_foreign_box=True
                ),
                NETWORK_MODE_REMOTE,
            )
            self.assertEqual(
                classify_network_mode(box_reachable=False, is_local_fallback=True, vpn_active=False),
                NETWORK_MODE_REMOTE,
            )
            self.assertEqual(
                classify_network_mode(box_reachable=True, is_local_fallback=False, vpn_active=True),
                NETWORK_MODE_VPN,
            )
            self.assertEqual(
                classify_network_mode(box_reachable=False, is_local_fallback=True, vpn_active=True),
                NETWORK_MODE_VPN,
            )
