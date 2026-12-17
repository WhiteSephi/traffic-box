"""Offscreen Qt UI tests for PingHistoryGraphWidget, HourlyProfileWidget, and PingHistoryTab."""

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
from src.config import AppConfig
from src.ui.health_dialog import InternetHealthDialog
from src.ui.ping_history_view import PingHistoryTab

_app = QApplication.instance() or QApplication(sys.argv)


class TestPingHistoryView(unittest.TestCase):
    """Verify opt-in flow, paused banner, offscreen rendering, and idle filter."""

    def test_optin_page_shown_when_disabled_and_no_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AppConfig()
            cfg.enable_ping_history = False
            store = PingHistoryStore(db_path=Path(tmp) / "ping_history.db", enabled=False)
            tab = PingHistoryTab(cfg, store)
            try:
                self.assertEqual(tab.stack.currentIndex(), 0)
                self.assertFalse(store.db_exists())
            finally:
                tab.set_active(False)
                tab.deleteLater()
                _app.processEvents()
                store.close()

    def test_active_rendering_with_gaps_loss_and_idle_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            cfg = AppConfig()
            cfg.enable_ping_history = True
            store = PingHistoryStore(db_path=db_path, enabled=True)

            now = (int(time.time()) // 60) * 60
            t1 = now - 600
            t2 = now - 120
            for i in range(5):
                store.record_sample(
                    12.0,
                    1.0,
                    ping_lost=False,
                    line_utilization=0.1,
                    endpoint="1.1.1.1",
                    lan_ping_ms=1.1,
                    dns_ms=15.0,
                    dns_ok=True,
                    now_ts=t1 + i,
                )
            for i in range(5):
                store.record_sample(None, 0.0, ping_lost=True, line_utilization=0.1, endpoint="1.1.1.1", now_ts=t2 + i)
            store.flush(min_samples=1)
            store.record_health_status("dns_error", short_tag="DNS-Störung", reason="Timeout", dns_ok=False, now_ts=t1)
            store.record_health_status("stable", now_ts=t1 + 60)

            dlg = InternetHealthDialog(cfg, ping_history=store, initial_tab=InternetHealthDialog.TAB_HISTORY)
            try:
                with patch.object(cfg, "save"):
                    dlg.resize(620, 560)
                    dlg.show()
                    _app.processEvents()

                    self.assertEqual(dlg.tabs.currentIndex(), InternetHealthDialog.TAB_HISTORY)
                    self.assertEqual(dlg.history_tab.stack.currentIndex(), 1)
                    self.assertLessEqual(dlg.history_tab.minimumSizeHint().width(), 460)
                    self.assertIn("12,0 ms", dlg.history_tab._kpi_ping_val.text())
                    self.assertIn("50,00 %", dlg.history_tab._kpi_loss_val.text())

                    # Toggle idle-only & DNS overlay and paint
                    dlg.history_tab.chk_show_dns.setChecked(True)
                    dlg.history_tab.chk_idle_only.setChecked(True)
                    _app.processEvents()
                    dlg.history_tab.graph_widget.repaint()
                    dlg.history_tab.hourly_widget.repaint()
                    _app.processEvents()

                    # Switch to Chronicle subview (Option A) and verify narrow-width compatibility
                    dlg.history_tab.btn_view_events.click()
                    _app.processEvents()
                    self.assertEqual(dlg.history_tab.view_stack.currentIndex(), 1)
                    self.assertEqual(dlg.history_tab._ev_count_val.text(), "1")
                    self.assertLessEqual(dlg.history_tab.minimumSizeHint().width(), 460)

                    dlg.close()
            finally:
                dlg.history_tab.set_active(False)
                dlg.deleteLater()
                _app.processEvents()
                store.close()

    def test_paused_banner_when_disabled_but_db_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            cfg = AppConfig()
            cfg.enable_ping_history = True
            store = PingHistoryStore(db_path=db_path, enabled=True)
            now = (int(time.time()) // 60) * 60
            for i in range(5):
                store.record_sample(14.0, 1.2, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=now - 120 + i)
            store.flush(min_samples=1)
            store.configure(enabled=False, retention_days=730)

            cfg.enable_ping_history = False
            tab = PingHistoryTab(cfg, store)
            try:
                self.assertEqual(tab.stack.currentIndex(), 1)
                self.assertFalse(tab.paused_banner.isHidden())
            finally:
                tab.set_active(False)
                tab.deleteLater()
                _app.processEvents()
                store.close()

    def test_chart_height_stays_compact_with_many_hidden_events(self) -> None:
        """Hidden chronicle event cards must not stretch the Ping+Jitter chart page."""
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            cfg = AppConfig()
            cfg.enable_ping_history = True
            store = PingHistoryStore(db_path=db_path, enabled=True)

            now = (int(time.time()) // 60) * 60
            for i in range(40):
                t_ev = now - (40 - i) * 120
                store.record_health_status(
                    "degraded",
                    short_tag="Hoher Ping",
                    reason=f"Spitze #{i}",
                    now_ts=t_ev,
                )
                store.record_health_status("stable", now_ts=t_ev + 30)

            dlg = InternetHealthDialog(cfg, ping_history=store, initial_tab=InternetHealthDialog.TAB_HISTORY)
            try:
                with patch.object(cfg, "save"):
                    dlg.resize(860, 620)
                    dlg.show()
                    _app.processEvents()

                    tab = dlg.history_tab
                    self.assertEqual(tab.view_stack.currentIndex(), 0)
                    self.assertLessEqual(tab.graph_widget.maximumHeight(), 320)
                    chart_hint_h = tab.view_stack.sizeHint().height()
                    self.assertLess(chart_hint_h, 700)
                    # Actual rendered tab & KPI card heights inside QScrollArea must stay compact
                    self.assertLess(tab.height(), 850)
                    kpi_card = tab._kpi_ping_val.parentWidget()
                    self.assertIsNotNone(kpi_card)
                    self.assertLess(kpi_card.height(), 110)

                    tab.btn_view_events.click()
                    _app.processEvents()
                    events_hint_h = tab.view_stack.sizeHint().height()
                    self.assertGreater(events_hint_h, chart_hint_h)

                    # Stage cards and pipeline bar in live tab must expand horizontally
                    dlg.tabs.setCurrentIndex(InternetHealthDialog.TAB_LIVE)
                    _app.processEvents()
                    self.assertGreater(dlg.lbl_stage_lan.width(), 300)
                    self.assertGreater(dlg.pipeline_bar.width(), 600)

                    dlg.close()
            finally:
                dlg.history_tab.set_active(False)
                dlg.deleteLater()
                _app.processEvents()
                store.close()

    def test_network_mode_filter_combo_separates_local_and_vpn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            cfg = AppConfig()
            cfg.enable_ping_history = True
            store = PingHistoryStore(db_path=db_path, enabled=True)
            now = (int(time.time()) // 60) * 60
            for i in range(6):
                store.record_sample(18.0, 1.5, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", lan_ping_ms=2.0, network_mode="local", now_ts=now - 300 + i)
            for i in range(6):
                store.record_sample(84.0, 10.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", lan_ping_ms=76.0, network_mode="vpn", now_ts=now - 180 + i)
            store.flush(min_samples=1)

            tab = PingHistoryTab(cfg, store=store)
            try:
                tab.refresh_data()
                self.assertFalse(tab.cmb_network_mode.isHidden())
                self.assertGreaterEqual(tab.cmb_network_mode.count(), 3)

                idx_local = tab.cmb_network_mode.findData("local")
                self.assertGreaterEqual(idx_local, 0)
                tab.cmb_network_mode.setCurrentIndex(idx_local)
                _app.processEvents()
                self.assertIn("18,0", tab._kpi_ping_val.text())

                idx_vpn = tab.cmb_network_mode.findData("vpn")
                self.assertGreaterEqual(idx_vpn, 0)
                tab.cmb_network_mode.setCurrentIndex(idx_vpn)
                _app.processEvents()
                self.assertIn("84,0", tab._kpi_ping_val.text())
            finally:
                tab.set_active(False)
                tab.deleteLater()
                _app.processEvents()
                store.close()

    def test_compress_gaps_toggle_persists_and_shrinks_pause_width(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            cfg = AppConfig()
            cfg.enable_ping_history = True
            cfg.ping_history_compress_gaps = False
            store = PingHistoryStore(db_path=db_path, enabled=True)
            now = (int(time.time()) // 60) * 60
            # Two 5-minute active blocks separated by a 6-hour pause
            for m in range(5):
                store.record_sample(20.0, 2.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=now - (7 * 3600) + m * 60)
            for m in range(5):
                store.record_sample(40.0, 4.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=now - 600 + m * 60)
            store.flush(min_samples=1)

            tab = PingHistoryTab(cfg, store=store)
            try:
                tab.refresh_data()
                self.assertFalse(tab.chk_compress_gaps.isChecked())
                coords_lin, gaps_lin = tab.graph_widget._compute_x_layout(0.0, 500.0)
                self.assertEqual(gaps_lin, [])
                lin_pause_px = coords_lin[5] - coords_lin[4]
                self.assertGreater(lin_pause_px, 400.0)

                with patch.object(cfg, "save") as mock_save:
                    tab.chk_compress_gaps.setChecked(True)
                    _app.processEvents()
                    self.assertTrue(cfg.ping_history_compress_gaps)
                    mock_save.assert_called_once()

                coords_cmp, gaps_cmp = tab.graph_widget._compute_x_layout(0.0, 500.0)
                self.assertEqual(len(gaps_cmp), 1)
                cmp_pause_px = coords_cmp[5] - coords_cmp[4]
                self.assertLess(cmp_pause_px, 25.0)
                # Ensure paintEvent runs cleanly with compressed gaps
                tab.graph_widget.resize(520, 250)
                tab.graph_widget.grab()
            finally:
                tab.set_active(False)
                tab.deleteLater()
                _app.processEvents()
                store.close()
