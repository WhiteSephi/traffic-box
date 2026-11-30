"""Offscreen Qt UI tests for PingHistoryGraphWidget, HourlyProfileWidget, and PingHistoryTab."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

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
            self.assertEqual(tab.stack.currentIndex(), 0)
            self.assertFalse(store.db_exists())
            store.close()

    def test_active_rendering_with_gaps_loss_and_idle_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            cfg = AppConfig()
            cfg.enable_ping_history = True
            store = PingHistoryStore(db_path=db_path, enabled=True)

            now = int(__import__("time").time())
            t1 = now - 600
            t2 = now - 120
            for i in range(5):
                store.record_sample(12.0, 1.0, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=t1 + i)
            for i in range(5):
                store.record_sample(None, 0.0, ping_lost=True, line_utilization=0.1, endpoint="1.1.1.1", now_ts=t2 + i)
            store.flush(min_samples=1)

            dlg = InternetHealthDialog(cfg, ping_history=store, initial_tab=InternetHealthDialog.TAB_HISTORY)
            dlg.resize(620, 560)
            dlg.show()
            _app.processEvents()

            self.assertEqual(dlg.tabs.currentIndex(), InternetHealthDialog.TAB_HISTORY)
            self.assertEqual(dlg.history_tab.stack.currentIndex(), 1)
            self.assertIn("12,0 ms", dlg.history_tab._kpi_ping_val.text())
            self.assertIn("50,00 %", dlg.history_tab._kpi_loss_val.text())

            # Toggle idle-only filter and paint
            dlg.history_tab.chk_idle_only.setChecked(True)
            _app.processEvents()
            dlg.history_tab.graph_widget.repaint()
            dlg.history_tab.hourly_widget.repaint()
            _app.processEvents()

            dlg.close()
            store.close()

    def test_paused_banner_when_disabled_but_db_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ping_history.db"
            cfg = AppConfig()
            cfg.enable_ping_history = True
            store = PingHistoryStore(db_path=db_path, enabled=True)
            now = int(__import__("time").time())
            for i in range(5):
                store.record_sample(14.0, 1.2, ping_lost=False, line_utilization=0.1, endpoint="1.1.1.1", now_ts=now - 120 + i)
            store.flush(min_samples=1)
            store.configure(enabled=False, retention_days=730)

            cfg.enable_ping_history = False
            tab = PingHistoryTab(cfg, store)
            self.assertEqual(tab.stack.currentIndex(), 1)
            self.assertFalse(tab.paused_banner.isHidden())
            store.close()
