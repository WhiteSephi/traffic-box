"""Unit tests for src/ui/online_counter_view.py."""

from __future__ import annotations

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from src.api.models import OnlineCounterStats, PeriodCounter, TrafficSample
from src.config import AppConfig
from src.ui.online_counter_view import OnlineCounterView

_app = QApplication.instance() or QApplication(sys.argv)


class TestOnlineCounterView(unittest.TestCase):
    """Test OnlineCounterView fallback and Online-Zähler card labels."""

    def setUp(self) -> None:
        self.config = AppConfig()
        self.view = OnlineCounterView(self.config, on_open_settings=lambda: None)

    def tearDown(self) -> None:
        self.view.deleteLater()

    def test_fallback_labels_use_since_router_start(self) -> None:
        """Verify UPnP total counter card is labeled 'Seit Router-Start' without WAN uptime."""
        sample = TrafficSample(
            uptime_seconds=76500,  # 21h 15m
            total_bytes_received=500_000_000_000,
            total_bytes_sent=25_000_000_000,
            session_bytes_received=16_540_000,
            session_bytes_sent=2_170_000,
            online_counters=OnlineCounterStats(is_available=False),
        )
        self.view.update_from_sample(sample)

        self.assertEqual(self.view.cards[0].lbl_period.text(), "Seit Widget-Start")
        self.assertEqual(self.view.cards[1].lbl_period.text(), "Seit Router-Start")
        self.assertNotIn("Seit Verbindung", self.view.cards[1].lbl_period.text())
        self.assertNotIn("21h 15m", self.view.cards[1].lbl_period.text())

    def test_online_counters_labels_when_available(self) -> None:
        """Verify Online-Zähler mode displays all five Fritz!OS period cards."""
        sample = TrafficSample(
            online_counters=OnlineCounterStats(
                today=PeriodCounter(received_bytes=1_000_000, sent_bytes=200_000),
                yesterday=PeriodCounter(received_bytes=2_000_000, sent_bytes=400_000),
                this_week=PeriodCounter(received_bytes=3_000_000, sent_bytes=600_000),
                this_month=PeriodCounter(received_bytes=4_000_000, sent_bytes=800_000),
                last_month=PeriodCounter(received_bytes=5_000_000, sent_bytes=1_000_000),
                is_available=True,
            )
        )
        self.view.update_from_sample(sample)

        expected = [
            "Heute",
            "Gestern",
            "Aktuelle Woche",
            "Aktueller Monat",
            "Vormonat",
        ]
        self.assertEqual([card.lbl_period.text() for card in self.view.cards], expected)


if __name__ == "__main__":
    unittest.main()
