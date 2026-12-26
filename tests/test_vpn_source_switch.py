"""Unit tests for the VPN header source switch (VPN | Lokal) and parallel graph histories."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from src.api.local_traffic import _read_linux_adapter_bytes
from src.api.models import TrafficSample
from src.api.upnp_client import detect_physical_default_gateway
from src.api.worker import PollingWorker
from src.config import AppConfig
from src.ui.graph_canvas import SplitTrafficGraphWidget
from src.ui.widget import TrafficBox


def _get_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app  # type: ignore[return-value]


class TestVpnLocalTrafficHelpers(unittest.TestCase):
    """Tests for VPN tunnel deduplication and physical default gateway detection."""

    def test_linux_adapter_skips_vpn_tunnel_when_physical_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc_dev = Path(tmp) / "dev"
            proc_dev.write_text(
                "Inter-|   Receive |  Transmit\n"
                " face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed\n"
                "    lo: 1000 1 0 0 0 0 0 0 1000 1 0 0 0 0 0 0\n"
                " wlan0: 5000 1 0 0 0 0 0 0 2000 1 0 0 0 0 0 0\n"
                "   wg0: 4800 1 0 0 0 0 0 0 1900 1 0 0 0 0 0 0\n",
                encoding="utf-8",
            )
            rx, tx, ok = _read_linux_adapter_bytes(proc_dev_path=proc_dev, sys_net_dir=Path(tmp))
            self.assertTrue(ok)
            self.assertEqual(rx, 5000)
            self.assertEqual(tx, 2000)

    def test_detect_physical_default_gateway_skips_tunnel(self) -> None:
        # 0101A8C0 -> 192.168.1.1, 01B2A8C0 -> 192.168.178.1 (little-endian hex)
        with tempfile.TemporaryDirectory() as tmp:
            route_file = Path(tmp) / "route"
            route_file.write_text(
                "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
                "wg0\t00000000\t0101A8C0\t0003\t0\t0\t0\t00000000\n"
                "wlan0\t00000000\t01B2A8C0\t0003\t0\t0\t600\t00000000\n",
                encoding="utf-8",
            )
            gw = detect_physical_default_gateway(proc_route_path=route_file)
            self.assertEqual(gw, "192.168.178.1")


class TestWorkerVpnSourceSwitch(unittest.TestCase):
    """Tests for PollingWorker two-stage local source switching while VPN is active."""

    def _make_worker(self) -> PollingWorker:
        cfg = AppConfig()
        cfg.enable_internet_health = False
        cfg.enable_ping_graph = False
        cfg.enable_ping_history = False
        cfg.enable_dns_monitor = False
        cfg.enable_guest_monitor = False
        cfg.enable_local_traffic_monitor = False
        cfg.fritzbox_host = "198.51.100.1"
        cfg.bound_box_udn = "uuid:12345678-0000-0000-0000-001122334455"
        worker = PollingWorker(cfg)
        worker.net_health.tick = MagicMock(return_value=(12.0, 1.5, "", None))
        worker._is_vpn_active = MagicMock(return_value=True)
        worker._is_metered_connection = MagicMock(return_value=False)
        return worker

    def test_worker_vpn_switch_to_local_foreign_box(self) -> None:
        worker = self._make_worker()
        home_sample = TrafficSample(
            box_reachable=True,
            is_connected=True,
            box_udn="uuid:12345678-0000-0000-0000-001122334455",
            box_name="FRITZ!Box 7590",
            download_bps=5_000_000.0,
            upload_bps=1_000_000.0,
            max_download_bps=12_500_000.0,
            max_upload_bps=2_500_000.0,
        )
        foreign_sample = TrafficSample(
            box_reachable=True,
            is_connected=True,
            box_udn="uuid:99999999-0000-0000-0000-001122334455",
            box_name="FRITZ!Box 7530",
            download_bps=2_000_000.0,
            upload_bps=400_000.0,
            max_download_bps=6_250_000.0,
            max_upload_bps=1_250_000.0,
        )
        worker.upnp.fetch_sample = MagicMock(return_value=home_sample)
        worker._detect_local_gateway = MagicMock(return_value="192.168.178.1")
        worker.local_upnp.fetch_sample = MagicMock(return_value=foreign_sample)
        worker.set_vpn_source_mode("local")

        emitted: list[TrafficSample] = []
        worker.sample_ready.connect(emitted.append)
        worker.poll_once()

        self.assertEqual(len(emitted), 1)
        out = emitted[0]
        self.assertTrue(out.vpn_active)
        self.assertTrue(out.vpn_home_box_reachable)
        self.assertEqual(out.vpn_source_mode, "local")
        self.assertEqual(out.local_source_kind, "foreign_box")
        self.assertEqual(out.local_gateway_ip, "192.168.178.1")
        self.assertTrue(out.is_foreign_box)
        self.assertFalse(out.is_local_fallback)
        self.assertEqual(out.download_bps, 2_000_000.0)
        self.assertTrue(out.has_alt_sample)
        self.assertEqual(out.alt_download_bps, 5_000_000.0)
        self.assertFalse(out.alt_is_local_fallback)

    def test_worker_vpn_switch_to_local_pc_fallback(self) -> None:
        worker = self._make_worker()
        home_sample = TrafficSample(
            box_reachable=True,
            is_connected=True,
            box_udn="uuid:12345678-0000-0000-0000-001122334455",
            download_bps=8_000_000.0,
            upload_bps=1_500_000.0,
        )
        no_box = TrafficSample(box_reachable=False, is_connected=False)
        worker.upnp.fetch_sample = MagicMock(return_value=home_sample)
        worker._detect_local_gateway = MagicMock(return_value="192.168.1.1")
        worker.local_upnp.fetch_sample = MagicMock(return_value=no_box)
        worker.local_traffic.fetch_rates_bps = MagicMock(return_value=(1_200_000.0, 250_000.0, True))
        worker.set_vpn_source_mode("local")

        emitted: list[TrafficSample] = []
        worker.sample_ready.connect(emitted.append)
        worker.poll_once()

        self.assertEqual(len(emitted), 1)
        out = emitted[0]
        self.assertTrue(out.is_local_fallback)
        self.assertEqual(out.local_source_kind, "pc_adapter")
        self.assertEqual(out.download_bps, 1_200_000.0)
        self.assertTrue(out.has_alt_sample)
        self.assertEqual(out.alt_download_bps, 8_000_000.0)

    def test_worker_resets_vpn_source_mode_on_vpn_disconnect(self) -> None:
        worker = self._make_worker()
        worker.set_vpn_source_mode("local")
        worker._is_vpn_active = MagicMock(return_value=False)
        worker.upnp.fetch_sample = MagicMock(
            return_value=TrafficSample(
                box_reachable=True,
                is_connected=True,
                box_udn="uuid:12345678-0000-0000-0000-001122334455",
            )
        )
        emitted: list[TrafficSample] = []
        worker.sample_ready.connect(emitted.append)
        worker.poll_once()

        self.assertEqual(worker._vpn_source_mode, "vpn")
        self.assertFalse(emitted[0].vpn_active)
        self.assertEqual(emitted[0].vpn_source_mode, "vpn")


class TestGraphAndWidgetVpnSwitch(unittest.TestCase):
    """Tests for parallel graph ring-buffers and TrafficBox header switch visibility."""

    def setUp(self) -> None:
        _get_app()

    def test_graph_parallel_channel_histories(self) -> None:
        cfg = AppConfig()
        graph = SplitTrafficGraphWidget(cfg)

        graph.push_sample(
            down_bps=10_000.0,
            up_bps=2_000.0,
            guest_down_bps=0.0,
            guest_up_bps=0.0,
            link_max_down_bps=100_000.0,
            link_max_up_bps=20_000.0,
            is_local_fallback=False,
        )
        graph.push_background_channel_sample(
            "local",
            down_bps=3_000.0,
            up_bps=500.0,
            link_max_down_bps=0.0,
            link_max_up_bps=0.0,
            is_local_fallback=True,
        )

        self.assertEqual(graph._down_history[-1], 10_000.0)
        graph.set_active_channel("local")
        self.assertEqual(graph.active_channel, "local")
        self.assertEqual(graph._down_history[-1], 3_000.0)
        self.assertTrue(graph._is_local_fallback)

        graph.set_active_channel("vpn")
        self.assertEqual(graph.active_channel, "vpn")
        self.assertEqual(graph._down_history[-1], 10_000.0)
        self.assertFalse(graph._is_local_fallback)

    def test_widget_vpn_header_switch_visibility_and_toggle(self) -> None:
        cfg = AppConfig()
        with patch.object(TrafficBox, "_setup_worker_thread", return_value=None):
            widget = TrafficBox(cfg)
        try:
            widget._polling_started = False

            # Hidden without VPN
            widget._update_vpn_header_controls(TrafficSample(vpn_active=False))
            self.assertTrue(widget.vpn_switch_frame.isHidden())
            self.assertTrue(widget.lbl_vpn_only_badge.isHidden())

            # Segmented switch visible with VPN + reachable home box
            widget._update_vpn_header_controls(
                TrafficSample(vpn_active=True, vpn_home_box_reachable=True, vpn_source_mode="vpn")
            )
            self.assertFalse(widget.vpn_switch_frame.isHidden())
            self.assertTrue(widget.lbl_vpn_only_badge.isHidden())

            # Clicking Lokal emits signal and flips active channel
            emitted_modes: list[str] = []
            widget.request_set_vpn_source.connect(emitted_modes.append)
            widget.btn_src_local.click()
            self.assertEqual(emitted_modes[-1], "local")
            self.assertEqual(widget.graph_widget.active_channel, "local")

            widget.btn_src_vpn.click()
            self.assertEqual(emitted_modes[-1], "vpn")
            self.assertEqual(widget.graph_widget.active_channel, "vpn")

            # Badge only (no switch) when VPN active without home box
            widget._update_vpn_header_controls(
                TrafficSample(vpn_active=True, vpn_home_box_reachable=False, vpn_source_mode="local")
            )
            self.assertTrue(widget.vpn_switch_frame.isHidden())
            self.assertFalse(widget.lbl_vpn_only_badge.isHidden())
        finally:
            widget.close()


if __name__ == "__main__":
    unittest.main()
