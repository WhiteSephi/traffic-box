"""Unit tests for PollingWorker local traffic fallback when no Fritz!Box is reachable."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch
import unittest

from src.api.models import OnlineCounterStats, TrafficSample
from src.api.worker import PollingWorker
from src.config import AppConfig


class TestWorkerLocalFallback(unittest.TestCase):
    """Test automatic fallback to local adapter traffic when no Fritz!Box is reachable."""

    def _make_worker(self, enable_fallback: bool = True) -> PollingWorker:
        config = AppConfig(
            enable_local_fallback=enable_fallback,
            enable_ping_graph=False,
            enable_dns_monitor=False,
            enable_internet_health=False,
        )
        worker = PollingWorker(config)
        worker.net_health.tick = MagicMock(return_value=(None, 0.0, "", None))
        return worker

    def test_fallback_activates_when_box_unreachable(self) -> None:
        """When box_reachable=False and fallback enabled, local adapter traffic is used."""
        worker = self._make_worker(enable_fallback=True)
        worker.upnp.fetch_sample = MagicMock(
            return_value=TrafficSample(box_reachable=False, is_connected=False)
        )
        worker.local_traffic.fetch_rates_bps = MagicMock(return_value=(125_000.0, 25_000.0, True))
        worker.local_traffic._session_rx = 500_000
        worker.local_traffic._session_tx = 100_000

        samples: list[TrafficSample] = []
        worker.sample_ready.connect(samples.append)

        with patch("src.api.worker.time.monotonic", return_value=100.0):
            worker.poll_once()

        self.assertEqual(len(samples), 1)
        s = samples[0]
        self.assertFalse(s.box_reachable)
        self.assertTrue(s.is_local_fallback)
        self.assertTrue(s.is_connected)
        self.assertEqual(s.download_bps, 125_000.0)
        self.assertEqual(s.upload_bps, 25_000.0)
        self.assertEqual(s.session_bytes_received, 500_000)
        self.assertEqual(s.session_bytes_sent, 100_000)

    def test_fallback_disabled_keeps_offline(self) -> None:
        """When enable_local_fallback=False, unreachable box stays offline."""
        worker = self._make_worker(enable_fallback=False)
        worker.upnp.fetch_sample = MagicMock(
            return_value=TrafficSample(box_reachable=False, is_connected=False)
        )
        worker.local_traffic.fetch_rates_bps = MagicMock(return_value=(125_000.0, 25_000.0, True))

        samples: list[TrafficSample] = []
        worker.sample_ready.connect(samples.append)

        with patch("src.api.worker.time.monotonic", return_value=100.0):
            worker.poll_once()

        self.assertEqual(len(samples), 1)
        s = samples[0]
        self.assertFalse(s.box_reachable)
        self.assertFalse(s.is_local_fallback)
        self.assertFalse(s.is_connected)
        worker.local_traffic.fetch_rates_bps.assert_not_called()

    def test_upnp_cooldown_and_recovery(self) -> None:
        """UPnP is not re-probed during cooldown, and recovers once box is reachable again."""
        worker = self._make_worker(enable_fallback=True)
        worker.upnp.fetch_sample = MagicMock(
            return_value=TrafficSample(box_reachable=False, is_connected=False)
        )
        worker.local_traffic.fetch_rates_bps = MagicMock(return_value=(1000.0, 500.0, True))

        samples: list[TrafficSample] = []
        worker.sample_ready.connect(samples.append)

        # Tick 1 at t=100s: probes UPnP -> fails -> enters fallback
        with patch("src.api.worker.time.monotonic", return_value=100.0):
            worker.poll_once()
        self.assertEqual(worker.upnp.fetch_sample.call_count, 1)

        # Tick 2 at t=102s (within 10s cooldown): skips UPnP, still uses local fallback
        with patch("src.api.worker.time.monotonic", return_value=102.0):
            worker.poll_once()
        self.assertEqual(worker.upnp.fetch_sample.call_count, 1)
        self.assertTrue(samples[-1].is_local_fallback)

        # Tick 3 at t=111s (cooldown expired): probes UPnP -> box is back!
        worker.upnp.fetch_sample.return_value = TrafficSample(
            box_reachable=True, is_connected=True, download_bps=9999.0, upload_bps=3333.0
        )
        with patch("src.api.worker.time.monotonic", return_value=111.0):
            worker.poll_once()
        self.assertEqual(worker.upnp.fetch_sample.call_count, 2)
        self.assertTrue(samples[-1].box_reachable)
        self.assertFalse(samples[-1].is_local_fallback)
        self.assertEqual(samples[-1].download_bps, 9999.0)

    def test_reset_session_resets_local_counters(self) -> None:
        """reset_session() resets both UPnP and local traffic session counters."""
        worker = self._make_worker(enable_fallback=True)
        worker.upnp.reset_session_counters = MagicMock()
        worker.local_traffic._session_rx = 12345
        worker.local_traffic._session_tx = 6789

        worker.reset_session()

        worker.upnp.reset_session_counters.assert_called_once()
        self.assertEqual(worker.local_traffic.session_bytes_received, 0)
        self.assertEqual(worker.local_traffic.session_bytes_sent, 0)

    def test_recent_home_box_outage_preserves_local_network_mode_and_error(self) -> None:
        """If the home FRITZ!Box was recently reachable and then drops with HTTP 500, mode stays 'local'."""
        worker = self._make_worker(enable_fallback=True)
        worker.local_traffic.fetch_rates_bps = MagicMock(return_value=(1000.0, 500.0, True))
        worker._is_vpn_active = MagicMock(return_value=False)

        samples: list[TrafficSample] = []
        worker.sample_ready.connect(samples.append)

        # 1. Home FRITZ!Box reachable
        worker.upnp.fetch_sample = MagicMock(
            return_value=TrafficSample(box_reachable=True, is_connected=True, download_bps=5000.0)
        )
        with patch("src.api.worker.time.monotonic", return_value=100.0):
            worker.poll_once()
        self.assertEqual(samples[-1].network_mode, "local")

        # 2. FRITZ!Box crashes with HTTP 500
        worker.upnp.fetch_sample = MagicMock(
            return_value=TrafficSample(
                box_reachable=False,
                is_connected=False,
                error_message="HTTP Error 500: Internal Server Error",
            )
        )
        with patch("src.api.worker.time.monotonic", return_value=105.0):
            worker.poll_once()
        self.assertEqual(samples[-1].network_mode, "local")
        self.assertEqual(samples[-1].error_message, "HTTP Error 500: Internal Server Error")

        # 3. During UPnP cooldown, error_message and 'local' mode remain preserved
        with patch("src.api.worker.time.monotonic", return_value=107.0):
            worker.poll_once()
        self.assertEqual(samples[-1].network_mode, "local")
        self.assertEqual(samples[-1].error_message, "HTTP Error 500: Internal Server Error")

        # 4. After grace period expires, falls back to 'remote'
        with patch("src.api.worker.time.monotonic", return_value=500.0):
            worker.poll_once()
        self.assertEqual(samples[-1].network_mode, "remote")

    def test_poll_once_coalesces_queued_bursts_and_emits_finished(self) -> None:
        """Back-to-back poll_once() calls within MIN_POLL_GAP_SEC are dropped while still emitting poll_finished."""
        worker = self._make_worker(enable_fallback=True)
        worker.upnp.fetch_sample = MagicMock(
            return_value=TrafficSample(box_reachable=True, is_connected=True)
        )

        samples: list[TrafficSample] = []
        finished_count = 0

        def _on_finished() -> None:
            nonlocal finished_count
            finished_count += 1

        worker.sample_ready.connect(samples.append)
        worker.poll_finished.connect(_on_finished)

        with patch("src.api.worker.time.monotonic", return_value=100.0):
            worker.poll_once()
        with patch("src.api.worker.time.monotonic", return_value=100.05):
            worker.poll_once()
        with patch("src.api.worker.time.monotonic", return_value=100.5):
            worker.poll_once()

        self.assertEqual(len(samples), 2)
        self.assertEqual(finished_count, 3)

    def test_online_counter_failure_respects_retry_cooldown(self) -> None:
        """Failed online counter queries are retried only after COUNTER_RETRY_COOLDOWN_SEC."""
        config = AppConfig(
            enable_guest_monitor=True,
            fritz_password="changeme",
            enable_local_fallback=False,
            enable_local_traffic_monitor=False,
            enable_ping_graph=False,
            enable_dns_monitor=False,
            enable_internet_health=False,
        )
        worker = PollingWorker(config)
        worker.net_health.tick = MagicMock(return_value=(None, 0.0, "", None))
        worker.upnp.fetch_sample = MagicMock(
            return_value=TrafficSample(box_reachable=True, is_connected=True)
        )
        worker.guest_client.fetch_guest_rates_bps = MagicMock(return_value=(0.0, 0.0, False))
        worker.guest_client.fetch_online_counters = MagicMock(
            return_value=OnlineCounterStats(is_available=False)
        )

        # Tick 0: attempts counter fetch and fails
        with patch("src.api.worker.time.monotonic", return_value=100.0):
            worker.poll_once()
            worker.wait_for_guest_poll()
        self.assertEqual(worker.guest_client.fetch_online_counters.call_count, 1)

        # Tick 1 (t=103s, past GUEST_POLL_INTERVAL_SEC but within 30s counter cooldown): must NOT retry counters
        with patch("src.api.worker.time.monotonic", return_value=103.0):
            worker.poll_once()
            worker.wait_for_guest_poll()
        self.assertEqual(worker.guest_client.fetch_online_counters.call_count, 1)

        # Tick 2 (t=131s, cooldown elapsed): retries counter fetch
        with patch("src.api.worker.time.monotonic", return_value=131.0):
            worker.poll_once()
            worker.wait_for_guest_poll()
        self.assertEqual(worker.guest_client.fetch_online_counters.call_count, 2)

    def test_slow_guest_poll_does_not_block_main_poll(self) -> None:
        """Main poll_once() emits sample immediately even when Fritz!OS guest WebUI blocks."""
        config = AppConfig(
            enable_guest_monitor=True,
            fritz_password="changeme",
            enable_local_fallback=False,
            enable_local_traffic_monitor=False,
            enable_ping_graph=False,
            enable_dns_monitor=False,
            enable_internet_health=False,
        )
        worker = PollingWorker(config)
        worker.net_health.tick = MagicMock(return_value=(None, 0.0, "", None))
        worker.upnp.fetch_sample = MagicMock(
            return_value=TrafficSample(
                box_reachable=True,
                is_connected=True,
                download_bps=500_000.0,
                upload_bps=100_000.0,
            )
        )

        guest_started = threading.Event()
        release_guest = threading.Event()

        def _blocking_guest() -> tuple[float, float, bool]:
            guest_started.set()
            release_guest.wait(timeout=2.0)
            return (120_000.0, 20_000.0, True)

        worker.guest_client.fetch_guest_rates_bps = MagicMock(side_effect=_blocking_guest)
        worker.guest_client.fetch_online_counters = MagicMock(
            return_value=OnlineCounterStats(is_available=True)
        )

        samples: list[TrafficSample] = []
        worker.sample_ready.connect(samples.append)

        try:
            with patch("src.api.worker.time.monotonic", return_value=100.0):
                worker.poll_once()

            self.assertEqual(len(samples), 1)
            self.assertFalse(samples[0].guest_active)
            self.assertTrue(guest_started.wait(timeout=1.0))
        finally:
            release_guest.set()

        worker.wait_for_guest_poll()

        with patch("src.api.worker.time.monotonic", return_value=101.0):
            worker.poll_once()

        self.assertEqual(len(samples), 2)
        self.assertTrue(samples[1].guest_active)
        self.assertEqual(samples[1].guest_download_bps, 120_000.0)
        self.assertEqual(samples[1].guest_upload_bps, 20_000.0)

    def test_slow_poll_logs_warning(self) -> None:
        """Poll cycles exceeding SLOW_POLL_WARN_SEC emit a warning with phase timings."""
        worker = self._make_worker(enable_fallback=False)
        worker.upnp.fetch_sample = MagicMock(
            return_value=TrafficSample(box_reachable=True, is_connected=True)
        )

        tick_times = iter([100.0, 100.0, 101.8, 101.8, 101.8, 101.8, 101.8, 101.8])
        with (
            patch("src.api.worker.time.monotonic", side_effect=lambda: next(tick_times, 101.8)),
            self.assertLogs("trafficbox.worker", level="WARNING") as cm,
        ):
            worker.poll_once()

        self.assertTrue(any("Slow poll cycle:" in msg for msg in cm.output))


if __name__ == "__main__":
    unittest.main()
