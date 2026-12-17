"""Clickable status pill and detailed Internet Health diagnosis & advice dialog."""

from __future__ import annotations

from datetime import datetime
import html
from typing import Callable

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QHideEvent, QMouseEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.api.internet_health import HealthEvaluator, _format_dns_error
from src.api.models import HealthStatus, TrafficSample
from src.api.ping_history import PingHistoryStore
from src.config import AppConfig
from src.ui.health_live_widgets import (
    ConnectionPipelineBar,
    MetricThresholdBar,
    StageStatusCard,
    style_badge_label,
)
from src.ui.ping_history_view import PingHistoryTab
from src.ui.tray import create_router_icon

_STATUS_META: dict[HealthStatus, tuple[str, str]] = {
    HealthStatus.STABLE: ("Stabil", "#00E676"),
    HealthStatus.DEGRADED: ("Eingeschränkt", "#FFAB00"),
    HealthStatus.DNS_ERROR: ("DNS-Störung", "#FF7043"),
    HealthStatus.ZOMBIE_WAN: ("Verbindung hängt", "#FF5252"),
    HealthStatus.OFFLINE: ("Offline", "#FF5252"),
    HealthStatus.LAN_ERROR: ("LAN-Problem", "#BB86FC"),
    HealthStatus.UNKNOWN: ("Prüfe…", "#94A3B8"),
}


class ClickablePillLabel(QLabel):
    """QLabel subclass emitting clicked() on left-click without triggering parent window drag."""

    clicked = Signal()

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._pressed = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            was_pressed = self._pressed
            self._pressed = False
            if was_pressed and self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


def build_health_advice(sample: TrafficSample) -> tuple[str, list[str]]:
    """Build context-aware diagnosis headline and actionable improvement tips in German."""
    h = sample.health
    st = h.status

    if st == HealthStatus.STABLE:
        bullets = [
            "Heimnetz, HTTPS, DNS und Latenz liegen im normalen Bereich — kein Handlungsbedarf."
        ]
        if not h.baseline_ready:
            bullets.append(
                "Hinweis: Normalwert wird noch gelernt (ca. 15 s geringe Auslastung nötig)."
            )
        if not h.ipv6_available:
            bullets.append(
                "Info: Auf diesem Gerät ist aktuell nur IPv4 aktiv; IPv6 wird deshalb neutral übersprungen."
            )
        return "Verbindung läuft stabil – kein Handlungsbedarf", bullets

    if st == HealthStatus.DEGRADED:
        reason_l = h.reason.lower()
        tag_l = h.short_tag.lower()
        is_remote = sample.network_mode == "remote" or sample.is_foreign_box
        is_vpn = sample.network_mode == "vpn"

        if h.is_line_saturated and ("latenz" in reason_l or "jitter" in reason_l or tag_l in ("hoher ping", "hoher jitter")):
            return (
                "Bufferbloat durch hohe Leitungsauslastung (meist keine ISP-Störung)",
                [
                    "Bei nahezu voller Down- oder Upload-Auslastung steigen Ping und Jitter technisch normal an — sobald der Transfer endet, normalisiert sich der Wert wieder.",
                    "Tipp 1: Im Router eine Priorisierung für Echtzeitanwendungen / Gaming bzw. VoIP aktivieren (z. B. FRITZ!Box: Internet → Filter → Priorisierung).",
                    "Tipp 2: Große Downloads, Cloud-Backups oder Updates bei Bedarf auf ca. 80–85 % der Leitungskapazität drosseln.",
                    "Tipp 3: Prüfen, ob ein anderes Gerät im Heimnetz den Upload komplett auslastet.",
                ],
            )

        if "latenz" in reason_l or "jitter" in reason_l or tag_l in ("hoher ping", "hoher jitter"):
            if is_remote:
                return (
                    "Erhöhte Latenz oder Jitter im Mobilfunk-/Unterwegs-Netz",
                    [
                        "Über Handy-Hotspot, Mobilfunk oder fremdes WLAN sind deutliche Ping-Spitzen und höherer Jitter (z. B. durch Funkzellen-Scheduling oder Energiespar-Wakeups) technisch typisch.",
                        "Tipp 1: Empfangsqualität am Hotspot/Handy prüfen und bei Bedarf näher ans Fenster legen oder 5-GHz-Hotspot bzw. USB-Tethering nutzen.",
                        "Tipp 2: TrafficBox verwendet im Modus „Unterwegs“ bereits gelockerte Schwellenwerte — erst anhaltende Spitzen > 250 ms oder Paketverlust werden gemeldet.",
                    ],
                )
            if is_vpn:
                return (
                    "Erhöhte Latenz oder Jitter über VPN-Tunnel",
                    [
                        "Aktiver VPN-Verkehr verursacht durch Verschlüsselung und Umwege über das VPN-Gateway höhere Antwortzeiten.",
                        "Tipp 1: Auslastung und Standort des VPN-Endpunkts bzw. der Heim-FRITZ!Box prüfen.",
                        "Tipp 2: Bei Bedarf kurz ohne VPN gegentesten, um lokale Netzprobleme auszuschließen.",
                    ],
                )
            lan_hint = (
                f" (aktuell {h.lan_ping_ms:.1f} ms)".replace(".", ",")
                if h.lan_ping_ms is not None
                else ""
            )
            return (
                "Erhöhte Latenz oder Jitter trotz geringer Auslastung",
                [
                    f"Vergleiche Stufe 1 (LAN-Ping{lan_hint}) mit dem WAN-Ping:",
                    "Ist der LAN-Ping > 5–10 ms: WLAN-Funkkanal / 5-GHz-Band, Repeater-Strecke oder LAN-Kabel prüfen.",
                    "Ist der LAN-Ping sauber (< 2 ms): Ursache liegt meist im Provider-Segment oder Peering (lokal kaum behebbar; zu Stoßzeiten beobachten und bei Dauerproblem dem Anbieter melden).",
                ],
            )

        if "verlust" in reason_l or tag_l.startswith("verlust"):
            return (
                "Paketverlust auf der Verbindung",
                [
                    "Zuerst prüfen, ob oben bereits im Heimnetz (LAN-Verlust %) Pakete verloren gehen — falls ja, WLAN-Verbindung oder LAN-Kabel/Switch testen.",
                    "Bei 0 % LAN-Verlust: Fehlerzähler/Leitungswerte im Router sowie Anschlusskabel und TAE-/Koax-/Glasfaser-Stecker kontrollieren.",
                    "Bleibt der Paketverlust im Leerlauf dauerhaft bestehen, liegt wahrscheinlich eine Leitungsstörung beim Internetanbieter vor.",
                ],
            )

        if "ipv4" in reason_l or "ipv6" in reason_l or tag_l in ("nur ipv4", "nur ipv6"):
            return (
                "Teilausfall im Dual-Stack (nur ein IP-Protokoll erreichbar)",
                [
                    "Bei „Nur IPv6“ ist häufig das DS-Lite-/AFTR-Gateway des Providers überlastet — ein „Neu verbinden“ im Router hilft oft sofort.",
                    "Bei „Nur IPv4“ prüfen, ob im Router IPv6-Unterstützung & Präfix-Delegation aktiv sind oder der PC-Adapter IPv6 per VPN deaktiviert hat.",
                ],
            )

        if "dns" in reason_l or tag_l == "dns langsam":
            if is_remote:
                return (
                    "Langsame DNS-Namensauflösung im Unterwegs-/Hotspot-Netz",
                    [
                        "Über Handy-Hotspots oder fremde WLANs antworten Mobilfunk-/Hotspot-DNS-Server bei ungecachten Abfragen häufig träger (über 500 ms).",
                        "Tipp 1: Mobilfunk-Empfang prüfen oder bei dauerhaft träger Namensauflösung einen schnellen verschlüsselten DNS (DoT/DoH) im System/Browser nutzen.",
                    ],
                )
            if is_vpn:
                return (
                    "Langsame DNS-Namensauflösung über VPN",
                    [
                        "DNS-Anfragen laufen durch den VPN-Tunnel und dauern dadurch länger als im lokalen Heimnetz.",
                        "Tipp 1: Prüfen, ob der im VPN konfigurierte DNS-Server (z. B. Heim-Router oder AdGuard) schnell erreichbar ist.",
                    ],
                )
            return (
                "Langsame DNS-Namensauflösung",
                [
                    "Upstream-DNS-Server im lokalen Resolver (z. B. AdGuard Home oder FRITZ!Box) prüfen und ggf. schnellere europäische DoT-/DoH-Server testen.",
                    "Bei lokalem AdGuard/Pi-hole prüfen, ob parallele Upstream-Abfragen aktiviert sind und das Host-System nicht ausgelastet ist.",
                ],
            )

        return (
            "Verbindungsqualität vorübergehend eingeschränkt",
            [
                "Messwerte weichen leicht vom Normalbereich ab — über „Jetzt prüfen“ direkt erneut testen."
            ],
        )

    if st == HealthStatus.DNS_ERROR:
        dns_lbl = h.dns_ip or "System-DNS"
        if h.ipv4_ok is False and h.ipv6_ok is True:
            return (
                "IPv4-Ausfall (nur IPv6 aktiv) – DNS-Abfrage ebenfalls fehlgeschlagen",
                [
                    f"IPv4-Ziele sind aktuell nicht erreichbar (IPv6 läuft noch) und der aktive DNS ({dns_lbl}) liefert Fehler oder läuft ins Timeout.",
                    "Ursache ist häufig ein kurzer Aussetzer am DS-Lite-/AFTR-Gateway oder im IPv4-Routing des Providers (nicht zwingend ein lokaler DNS-Defekt).",
                    "Tipp 1: Kurz abwarten oder in der FRITZ!Box „Neu verbinden“ auslösen, um eine neue IPv4-/AFTR-Verbindung aufzubauen.",
                    "Tipp 2: Prüfen, ob im Router oder lokalen DNS (AdGuard Home / Pi-hole) zusätzlich IPv6-Upstream-DNS-Server hinterlegt sind.",
                ],
            )
        return (
            "Internet per IP erreichbar – lokaler DNS-Server gestört",
            [
                f"Der direkte HTTPS-Check ins Internet funktioniert, aber der aktive DNS ({dns_lbl}) liefert Fehler oder antwortet nicht.",
                "Tipp 1: Lokalen DNS-Dienst (z. B. AdGuard Home / Pi-hole / Unbound) auf Erreichbarkeit prüfen und ggf. neu starten.",
                "Tipp 2: Upstream-Resolver in AdGuard/Router sowie korrekte Systemuhrzeit prüfen (wichtig für DNSSEC & verschlüsseltes DoT/DoH).",
                "Tipp 3: Falls nötig, im Router oder auf dem PC vorübergehend einen alternativen Fallback-DNS testen.",
            ],
        )

    if st == HealthStatus.ZOMBIE_WAN:
        return (
            "Kein Internet trotz aktiver Router-Verbindung",
            [
                "Die FRITZ!Box meldet zwar „Verbunden“, es kommen aber keine Internet-Daten durch.",
                "Tipp 1: In der Router-Oberfläche „Neu verbinden“ auslösen.",
                "Tipp 2: Falls das nicht hilft, Router/Modem ca. 30 Sekunden vom Strom trennen.",
                "Tipp 3: Bei häufigem Auftreten Ereignislog sichern und dem Anbieter melden.",
            ],
        )

    if st == HealthStatus.OFFLINE:
        if h.captive_portal_detected:
            return (
                "Captive Portal / WLAN-Anmeldung erforderlich",
                [
                    "HTTPS-Anfragen werden umgeleitet — vermutlich ist in diesem WLAN/Hotspot noch eine Anmeldung oder AGB-Bestätigung im Browser nötig."
                ],
            )
        if sample.box_reachable and not sample.is_local_fallback and not sample.physical_link_up:
            return (
                "Kein DSL-/Kabel-/Glasfaser-Sync am Router",
                [
                    "Der Router hat aktuell keine physikalische Verbindung zum Netz des Anbieters.",
                    "Tipp 1: Anschlusskabel zwischen Router/Modem und Wanddose auf festen Sitz prüfen.",
                    "Tipp 2: Power-/DSL-/Cable-LED am Router kontrollieren und bei Bedarf eine bekannte Netzstörung beim Anbieter prüfen.",
                ],
            )
        return (
            "Keine Internetverbindung",
            [
                "Der Router bzw. das Netz hat aktuell keinen funktionierenden Internetzugang.",
                "Tipp 1: Verbindungsstatus im Router prüfen und ggf. „Neu verbinden“ oder einen Router-Neustart durchführen.",
                "Tipp 2: Prüfen, ob eine Wartung oder Großstörung beim Internetanbieter vorliegt.",
            ],
        )

    if st == HealthStatus.LAN_ERROR:
        tips = [
            "Das Problem liegt im Heimnetz, nicht beim Internetanbieter.",
            "WLAN-Verbindung, LAN-Kabel, Switch oder Powerline/Repeater zwischen PC und Router prüfen.",
            "Prüfen, ob der Router Strom hat oder gerade neu startet.",
            "Aktive VPN-Clients oder strikte lokale Firewall-Regeln testen, die Gateway-/LAN-Verkehr blockieren könnten.",
        ]
        reason_l = h.reason.lower()
        if "neustart" in reason_l or "fritz!box:" in reason_l:
            tips.insert(
                1,
                "FRITZ!Box-Ereignislog (System → Ereignisse) prüfen – fehlende Einträge vor dem Vorfall deuten auf einen Router-Neustart oder Absturz hin.",
            )
        bullets = [tips[0]] + [f"Tipp {idx}: {text}" for idx, text in enumerate(tips[1:], start=1)]
        return (
            "Lokales Netzwerkproblem (Router/Gateway nicht erreichbar)",
            bullets,
        )

    return (
        "Erste Verbindungsprüfung läuft",
        [
            "TrafficBox sammelt gerade die ersten End-to-End-Messwerte (dauert nur wenige Sekunden).",
            "Falls dieser Status dauerhaft bleibt, prüfe in den Diagnose-Einstellungen, ob die aktive Internet-Erreichbarkeit aktiviert ist.",
        ],
    )


class InternetHealthDialog(QDialog):
    """Non-modal live diagnosis dialog showing multi-stage metrics, legend, and tips."""

    TAB_LIVE = 0
    TAB_HISTORY = 1
    TAB_LEGEND = 2

    def __init__(
        self,
        config: AppConfig,
        *,
        on_recheck: Callable[[], None] | None = None,
        on_open_settings: Callable[[], None] | None = None,
        ping_history: PingHistoryStore | None = None,
        on_history_config_changed: Callable[[], None] | None = None,
        parent: QWidget | None = None,
        initial_tab: int = 0,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self._on_recheck = on_recheck
        self._on_open_settings = on_open_settings
        self._ping_history = ping_history
        self._on_history_config_changed = on_history_config_changed
        self._last_icon_col = ""
        self._pending_restore_pos: QPoint | None = None
        self._geometry_saved_on_close: bool = False
        self._recheck_timer = QTimer(self)
        self._recheck_timer.setSingleShot(True)
        self._recheck_timer.timeout.connect(self._restore_recheck_button)

        self.setWindowTitle("TrafficBox – Internet-Diagnose & Status")
        self.setWindowIcon(create_router_icon(True))
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self.setMinimumSize(480, 420)

        self._apply_dialog_stylesheet()
        self._build_ui()
        self._restore_geometry()

        if 0 <= initial_tab < self.tabs.count():
            self.tabs.setCurrentIndex(initial_tab)

    def _restore_geometry(self) -> None:
        """Restore window position and size from config if visible on current screens."""
        cfg_w = max(480, self.config.health_width)
        cfg_h = max(420, self.config.health_height)
        self.resize(cfg_w, cfg_h)

        if self.config.health_pos_x != -1 or self.config.health_pos_y != -1:
            target_pt = QPoint(self.config.health_pos_x, self.config.health_pos_y)
            target_rect = QRect(target_pt, QSize(cfg_w, cfg_h))
            for screen in QApplication.screens():
                if screen.availableGeometry().intersects(target_rect):
                    self._pending_restore_pos = target_pt
                    self.move(target_pt)
                    return

        primary = QApplication.primaryScreen()
        if primary:
            avail = primary.availableGeometry()
            x = avail.x() + max(0, (avail.width() - cfg_w) // 2)
            y = avail.y() + max(0, (avail.height() - cfg_h) // 2)
            self.move(x, y)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._geometry_saved_on_close = False
        self.pipeline_bar.set_active(self.tabs.currentIndex() == self.TAB_LIVE)
        if self._pending_restore_pos is not None:
            pos = self._pending_restore_pos
            self._pending_restore_pos = None
            app = QApplication.instance()
            if app is None or app.platformName() != "wayland":
                QTimer.singleShot(50, lambda p=pos: self.move(p) if self.isVisible() else None)

    def _save_geometry_to_config(self) -> None:
        """Store current dialog position and size in config."""
        app = QApplication.instance()
        if app is None or app.platformName() != "wayland":
            self.config.health_pos_x = self.x()
            self.config.health_pos_y = self.y()
        if self.width() > 0 and self.height() > 0:
            self.config.health_width = self.width()
            self.config.health_height = self.height()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.pipeline_bar.set_active(False)
        self.history_tab.set_active(False)
        self._save_geometry_to_config()
        self._geometry_saved_on_close = True
        self.config.save()
        super().closeEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self.pipeline_bar.set_active(False)
        self.history_tab.set_active(False)
        if not self._geometry_saved_on_close:
            self._save_geometry_to_config()
        super().hideEvent(event)

    def _on_tab_changed(self, idx: int) -> None:
        self.pipeline_bar.set_active(idx == self.TAB_LIVE and self.isVisible())
        self.history_tab.set_active(idx == self.TAB_HISTORY)

    def accept(self) -> None:
        self._save_geometry_to_config()
        self._geometry_saved_on_close = True
        self.config.save()
        super().accept()

    def reject(self) -> None:
        self._save_geometry_to_config()
        self._geometry_saved_on_close = True
        self.config.save()
        super().reject()

    def _apply_dialog_stylesheet(self) -> None:
        self.setStyleSheet(
            """
            QDialog {
                background-color: #161B22;
                color: #E2E8F0;
            }
            QTabWidget::pane {
                border: 1px solid #2D3748;
                border-radius: 6px;
                background-color: #1A2029;
            }
            QTabBar::tab {
                background-color: #1E2631;
                color: #94A3B8;
                border: 1px solid #2D3748;
                border-bottom: none;
                border-top-left-radius: 5px;
                border-top-right-radius: 5px;
                padding: 6px 12px;
                margin-right: 3px;
            }
            QTabBar::tab:selected {
                background-color: #1A2029;
                color: #F8FAFC;
                font-weight: bold;
            }
            QGroupBox {
                border: 1px solid #2D3748;
                border-radius: 6px;
                margin-top: 10px;
                padding-top: 8px;
                font-weight: bold;
                color: #CBD5E1;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 5px;
            }
            QLabel {
                color: #E2E8F0;
            }
            QPushButton {
                background-color: #242D3A;
                color: #E2E8F0;
                border: 1px solid #3B4656;
                border-radius: 5px;
                padding: 5px 11px;
            }
            QPushButton:hover {
                background-color: #2E394A;
                border-color: #60A5FA;
            }
            QPushButton:disabled {
                color: #64748B;
            }
            QScrollArea, QWidget#TabScrollContent {
                background-color: #1A2029;
                border: none;
            }
            """
        )

    @staticmethod
    def _wrap_in_scroll(widget: QWidget) -> QScrollArea:
        if not widget.objectName():
            widget.setObjectName("TabScrollContent")
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(widget)
        return scroll

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        self.tabs = QTabWidget(self)
        root.addWidget(self.tabs, 1)

        # --- TAB 1: Aktuelle Diagnose ---
        tab_live = QWidget()
        live_layout = QVBoxLayout(tab_live)
        live_layout.setContentsMargins(10, 8, 10, 8)
        live_layout.setSpacing(7)

        # 1. Status Banner with Context Badges (Heimnetz / Unterwegs / VPN + Mobilfunk)
        self.banner_frame = QFrame()
        self.banner_frame.setObjectName("HealthBanner")
        banner_layout = QVBoxLayout(self.banner_frame)
        banner_layout.setContentsMargins(12, 9, 12, 9)
        banner_layout.setSpacing(4)

        top_banner_row = QHBoxLayout()
        top_banner_row.setSpacing(6)
        self.lbl_status_title = QLabel("Prüfe…")
        self.lbl_status_title.setStyleSheet("font-size: 11.5pt; font-weight: bold;")

        self.lbl_ctx_mode = QLabel("Heimnetz")
        style_badge_label(self.lbl_ctx_mode, "neutral", font_pt=7.6)
        self.lbl_ctx_mode.setVisible(False)

        self.lbl_ctx_mobile = QLabel("Mobilfunk")
        style_badge_label(self.lbl_ctx_mobile, "mobile", font_pt=7.6)
        self.lbl_ctx_mobile.setToolTip(
            "Betriebssystem meldet eine getaktete Verbindung / Handy-Hotspot.\n"
            "Für Unterwegs/Mobilfunk gelten entspannte Latenz- und DNS-Schwellenwerte."
        )
        self.lbl_ctx_mobile.setVisible(False)

        self.lbl_probe_meta = QLabel("Ausstehend")
        self.lbl_probe_meta.setStyleSheet("color: #94A3B8; font-size: 8pt;")
        self.lbl_probe_meta.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        top_banner_row.addWidget(self.lbl_status_title, 1)
        top_banner_row.addWidget(self.lbl_ctx_mode, 0)
        top_banner_row.addWidget(self.lbl_ctx_mobile, 0)
        top_banner_row.addWidget(self.lbl_probe_meta, 0)

        self.lbl_status_reason = QLabel("Erste Verbindungsprüfung läuft…")
        self.lbl_status_reason.setWordWrap(True)
        self.lbl_status_reason.setStyleSheet("color: #CBD5E1; font-size: 8.8pt;")

        banner_layout.addLayout(top_banner_row)
        banner_layout.addWidget(self.lbl_status_reason)
        live_layout.addWidget(self.banner_frame)

        # 2. Visual Connection Pipeline Bar (PC -> Gateway -> Internet -> DNS -> Qualität)
        self.pipeline_bar = ConnectionPipelineBar(self)
        live_layout.addWidget(self.pipeline_bar)

        # 3. Four Structured Stage Cards (2x2 Grid)
        cards_grid = QGridLayout()
        cards_grid.setSpacing(8)

        self.card_lan = StageStatusCard(
            "1. Lokales Netz & Gateway",
            tooltip="Prüft die lokale Verbindung von diesem Gerät bis zum Router bzw. Hotspot-Gateway.",
        )
        self.card_https = StageStatusCard(
            "2. Internet-Erreichbarkeit",
            tooltip="Testet unabhängige Prüfserver (Cloudflare & Google) über IPv4 und IPv6 direkt per HTTPS.",
        )
        self.card_dns = StageStatusCard(
            "3. Namensauflösung (DNS)",
            tooltip="Sendet eine direkte DNS-Abfrage ohne Zwischenspeicher (Cache), um echte DNS-Störungen zu erkennen.",
        )
        self.bar_dns = MetricThresholdBar(height=9)
        self.bar_dns.setToolTip("Balken: aktuelle DNS-Antwortzeit • Gelbe Markierung: Warnschwelle")
        self.card_dns.body_layout.addWidget(self.bar_dns)

        self.card_quality = StageStatusCard(
            "4. Leitungsqualität (letzte 15 s)",
            tooltip="Vergleicht aktuelle Ping-Spitzen (p85) und Schwankung (Jitter) mit dem gelernten Ruhe-Normalwert.",
        )
        self.card_quality.lbl_main.setVisible(False)

        self.lbl_ping_row = QLabel("Ping-Spitze (p85): -")
        self.lbl_ping_row.setStyleSheet("QLabel { color: #E2E8F0; font-size: 8.2pt; border: none; }")
        self.bar_ping = MetricThresholdBar(height=9)
        self.bar_ping.setToolTip("Weißer Strich: gelernter Normalwert • Gelber Strich: Warnschwelle")

        self.lbl_jitter_row = QLabel("Schwankung (Jitter): -")
        self.lbl_jitter_row.setStyleSheet("QLabel { color: #E2E8F0; font-size: 8.2pt; border: none; }")
        self.bar_jitter = MetricThresholdBar(height=9)
        self.bar_jitter.setToolTip("Weißer Strich: gelernter Normalwert • Gelber Strich: Warnschwelle")

        self.card_quality.body_layout.addWidget(self.lbl_ping_row)
        self.card_quality.body_layout.addWidget(self.bar_ping)
        self.card_quality.body_layout.addWidget(self.lbl_jitter_row)
        self.card_quality.body_layout.addWidget(self.bar_jitter)

        # Keep legacy attribute aliases pointing to the detail labels inside each card
        self.lbl_stage_lan = self.card_lan.lbl_detail
        self.lbl_stage_https = self.card_https.lbl_detail
        self.lbl_stage_dns = self.card_dns.lbl_detail
        self.lbl_stage_quality = self.card_quality.lbl_detail

        cards_grid.addWidget(self.card_lan, 0, 0)
        cards_grid.addWidget(self.card_https, 0, 1)
        cards_grid.addWidget(self.card_dns, 1, 0)
        cards_grid.addWidget(self.card_quality, 1, 1)
        cards_grid.setColumnStretch(0, 1)
        cards_grid.setColumnStretch(1, 1)
        live_layout.addLayout(cards_grid)

        # 4. Advice & Tips Card
        self.advice_frame = QFrame()
        self.advice_frame.setObjectName("AdviceCard")
        self.advice_frame.setStyleSheet(
            "QFrame#AdviceCard { background-color: #1C232E; border: 1px solid #2D3748; "
            "border-left: 3px solid #94A3B8; border-radius: 6px; }"
        )
        advice_layout = QVBoxLayout(self.advice_frame)
        advice_layout.setContentsMargins(12, 9, 12, 9)
        advice_layout.setSpacing(4)

        lbl_advice_kicker = QLabel("EINSCHÄTZUNG & HANDLUNGSTIPPS")
        lbl_advice_kicker.setStyleSheet(
            "QLabel { color: #94A3B8; font-size: 7.4pt; font-weight: bold; border: none; }"
        )
        self.lbl_advice_headline = QLabel("")
        self.lbl_advice_headline.setWordWrap(True)
        self.lbl_advice_headline.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_advice_headline.setStyleSheet("font-weight: bold; font-size: 9.5pt; color: #F8FAFC; border: none;")

        self.lbl_advice_body = QLabel("")
        self.lbl_advice_body.setWordWrap(True)
        self.lbl_advice_body.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_advice_body.setStyleSheet("color: #CBD5E1; font-size: 8.6pt; border: none;")

        advice_layout.addWidget(lbl_advice_kicker)
        advice_layout.addWidget(self.lbl_advice_headline)
        advice_layout.addWidget(self.lbl_advice_body)
        live_layout.addWidget(self.advice_frame)
        live_layout.addStretch(1)

        self.tabs.addTab(self._wrap_in_scroll(tab_live), "Aktuelle Diagnose")

        # --- TAB 2: Langzeitstatistik ---
        self.history_tab = PingHistoryTab(
            self.config,
            self._ping_history,
            on_config_changed=self._on_history_config_changed,
            parent=self,
        )
        self.tabs.addTab(self._wrap_in_scroll(self.history_tab), "Langzeitstatistik")

        # --- TAB 3: Status-Erklärung & Legende ---
        tab_legend = self._build_legend_tab()
        self.tabs.addTab(self._wrap_in_scroll(tab_legend), "Status-Erklärung && Legende")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # --- Bottom Action Buttons ---
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)

        self.btn_recheck = QPushButton("🔄 Jetzt prüfen")
        self.btn_recheck.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_recheck.clicked.connect(self._handle_recheck_clicked)

        self.btn_settings = QPushButton("⚙ Diagnose-Einstellungen...")
        self.btn_settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_settings.clicked.connect(self._handle_settings_clicked)

        self.btn_close = QPushButton("Schließen")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.close)

        btn_row.addWidget(self.btn_recheck)
        btn_row.addWidget(self.btn_settings)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_close)
        root.addLayout(btn_row)

    def _build_legend_tab(self) -> QWidget:
        """Build the static reference tab explaining all 5 statuses and measurement logic."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        cards = [
            (
                "#00E676",
                "🟢 Stabil",
                "Heimnetz ok, HTTPS-204-Quorum ok (IPv4 + ggf. IPv6), Uncached-DNS ≤ 200 ms (unterwegs/VPN: ≤ 500 ms), Latenz/Jitter im gelernten Korridor, kein aktueller Verlust.",
                "Internet funktioniert normal.",
                "Alles in Ordnung.",
            ),
            (
                "#FFAB00",
                "🟡 Eingeschränkt",
                "Internet erreichbar, aber Verlust (≥ 2 Drops), p85-Latenz/Jitter über dem Ruhe-Korridor, DNS > 200 ms (unterwegs/VPN: > 500 ms) oder Dual-Stack-Teilausfall.",
                "Leitung nutzbar, aber gebremst oder einseitig gestört.",
                "Oft Bufferbloat bei Downloads, WLAN-/Mobilfunk-Schwankung oder hängendes DS-Lite-/IPv6-Gateway.",
            ),
            (
                "#FF7043",
                "🟠 DNS-Störung",
                "HTTPS-Tests ins Internet ok, aber direkte DNS-Anfrage (ohne Cache) schlägt fehl oder wird umgeleitet.",
                "Internet funktioniert, aber Domainnamen werden nicht mehr frisch aufgelöst.",
                "Gestörter lokaler DNS-Dienst (AdGuard/Pi-hole), Upstream-Resolver oder falsche Systemzeit.",
            ),
            (
                "#FF5252",
                "🔴 Offline / Verbindung hängt",
                "Heimnetz ok, aber alle HTTPS-Verbindungstests (Cloudflare & Google) scheitern oder > 20 % Verlust.",
                "Kein Internetverkehr möglich (auch wenn die FRITZ!Box noch „Verbunden“ meldet).",
                "Hängende Provider-Session, fehlender Router-Sync, Anmeldeportal (Captive Portal) oder Netzausfall.",
            ),
            (
                "#BB86FC",
                "🟣 LAN-Problem",
                "Router/Gateway per UPnP & Ping nicht erreichbar oder > 10 % Paketverlust bereits bis zum Gateway.",
                "Störung liegt im lokalen Heimnetz, nicht beim Internetanbieter.",
                "Abgebrochenes WLAN, defektes LAN-Kabel, hängender Switch/Repeater oder blockierende VPN-/Firewall-Regel.",
            ),
        ]

        for accent, title, cond, meaning, cause in cards:
            card = QFrame()
            card.setStyleSheet(
                f"QFrame {{ background-color: #1E2530; border: 1px solid #2D3748; "
                f"border-left: 4px solid {accent}; border-radius: 5px; }}"
            )
            c_layout = QVBoxLayout(card)
            c_layout.setContentsMargins(10, 7, 10, 7)
            c_layout.setSpacing(3)

            lbl_t = QLabel(title)
            lbl_t.setStyleSheet(f"color: {accent}; font-weight: bold; font-size: 9.5pt; border: none;")
            lbl_body = QLabel(
                f"<b>Bedingung:</b> {html.escape(cond)}<br>"
                f"<b>Bedeutung:</b> {html.escape(meaning)}<br>"
                f"<b>Typische Ursache:</b> {html.escape(cause)}"
            )
            lbl_body.setWordWrap(True)
            lbl_body.setTextFormat(Qt.TextFormat.RichText)
            lbl_body.setStyleSheet("color: #CBD5E1; font-size: 8.4pt; border: none;")

            c_layout.addWidget(lbl_t)
            c_layout.addWidget(lbl_body)
            layout.addWidget(card)

        how_group = QGroupBox("Wie TrafficBox misst")
        how_layout = QVBoxLayout(how_group)
        how_layout.setContentsMargins(10, 8, 10, 8)
        lbl_how = QLabel(
            "• <b>Dual-Stack HTTPS (204):</b> Prüft 2 unabhängige Ziele (Cloudflare & Google) — ein einzelnes Ziel löst keinen Alarm aus.<br>"
            "• <b>Direkte DNS-Prüfung:</b> Fragt Zufalls-Subdomains ab (30 s / 5 s bei Störung), um lokale DNS-Caches zu umgehen.<br>"
            "• <b>Live-Verlauf & Normalwert:</b> Lernt die Ruhe-Latenz bei geringer Last (&lt; 40 %) und erholt sich nach Downloads in ca. 15–20 s.<br>"
            "• <b>Verzögerter Alarm:</b> Erst nach 2 Fehlversuchen, um kurze Einzel-Aussetzer abzufangen."
        )
        lbl_how.setWordWrap(True)
        lbl_how.setTextFormat(Qt.TextFormat.RichText)
        lbl_how.setStyleSheet("color: #CBD5E1; font-size: 8.4pt;")
        how_layout.addWidget(lbl_how)
        layout.addWidget(how_group)
        layout.addStretch(1)
        return tab

    def _handle_recheck_clicked(self) -> None:
        self.btn_recheck.setEnabled(False)
        self.btn_recheck.setText("⏳ Prüfe…")
        self.pipeline_bar.trigger_recheck_pulse()
        if self._on_recheck is not None:
            self._on_recheck()
        self._recheck_timer.start(1500)

    def _restore_recheck_button(self) -> None:
        self.btn_recheck.setEnabled(True)
        self.btn_recheck.setText("🔄 Jetzt prüfen")

    def _handle_settings_clicked(self) -> None:
        if self._on_open_settings is not None:
            self._on_open_settings()

    def update_from_sample(self, sample: TrafficSample, down_pct: float = 0.0, up_pct: float = 0.0) -> None:
        """Refresh live banner, pipeline, 4 stage cards, threshold bars, and tips from a TrafficSample."""
        h = sample.health
        st = h.status
        status_name, status_col = _STATUS_META.get(st, ("Unbekannt", "#94A3B8"))

        if status_col != self._last_icon_col:
            self._last_icon_col = status_col
            self.setWindowIcon(create_router_icon(sample.is_connected, status_color=status_col))

        self.banner_frame.setStyleSheet(
            f"QFrame#HealthBanner {{ background-color: #1E2530; border: 1px solid #2D3748; "
            f"border-left: 4px solid {status_col}; border-radius: 6px; }}"
        )
        self.advice_frame.setStyleSheet(
            f"QFrame#AdviceCard {{ background-color: #1C232E; border: 1px solid #2D3748; "
            f"border-left: 3px solid {status_col}; border-radius: 6px; }}"
        )
        self.lbl_status_title.setText(status_name)
        self.lbl_status_title.setStyleSheet(f"color: {status_col}; font-size: 11.5pt; font-weight: bold;")

        # Context Pills (Heimnetz / Unterwegs / VPN + optional Mobilfunk)
        nm = sample.network_mode
        if nm == "vpn":
            self.lbl_ctx_mode.setText("VPN")
            style_badge_label(self.lbl_ctx_mode, "info", font_pt=7.6)
            self.lbl_ctx_mode.setVisible(True)
        elif nm == "remote" or sample.is_foreign_box:
            self.lbl_ctx_mode.setText("Unterwegs")
            style_badge_label(self.lbl_ctx_mode, "info", font_pt=7.6)
            self.lbl_ctx_mode.setVisible(True)
        elif nm == "local":
            self.lbl_ctx_mode.setText("Heimnetz")
            style_badge_label(self.lbl_ctx_mode, "ok", font_pt=7.6)
            self.lbl_ctx_mode.setVisible(True)
        else:
            self.lbl_ctx_mode.setVisible(False)
        self.lbl_ctx_mobile.setVisible(bool(sample.is_metered))

        if h.last_probe_ts > 0:
            ts_str = datetime.fromtimestamp(h.last_probe_ts).strftime("%H:%M:%S")
            mode_str = "Schnellprüfung (5 s)" if h.in_burst_mode else f"Normal ({self.config.health_probe_interval_sec} s)"
            self.lbl_probe_meta.setText(f"Zuletzt geprüft: {ts_str} • {mode_str}")
        else:
            self.lbl_probe_meta.setText("Ausstehend…")

        if not self.config.enable_internet_health:
            self.lbl_status_reason.setText("Aktive Internet-Erreichbarkeitsprüfung ist in den Einstellungen deaktiviert.")
        else:
            self.lbl_status_reason.setText(h.reason or "Erste Verbindungsprüfung läuft…")

        # --- Stage 1: LAN / Gateway ---
        gw_txt = h.gateway_ip or "-"
        lan_rtt = f"{h.lan_ping_ms:.1f} ms".replace(".", ",") if h.lan_ping_ms is not None else "n/a"
        is_vpn = nm == "vpn"
        if sample.is_local_fallback:
            router_state = "Lokal-Fallback (VPN)" if is_vpn else "Lokal-Fallback (ohne Box)"
        elif not sample.box_reachable:
            router_state = "UPnP nicht erreichbar"
        elif not sample.physical_link_up:
            router_state = "Kein DSL-/WAN-Sync"
        elif not sample.wan_connected:
            router_state = "Sync OK, WAN getrennt"
        else:
            router_state = "UPnP & Sync OK (via VPN)" if is_vpn else "UPnP & Sync OK"
        lan_loss = f" • Verlust: {h.lan_loss_pct:.0f} %" if h.lan_loss_pct > 0 else " • 0 % Verlust"
        gw_prefix = "FRITZ!Box (VPN)" if (is_vpn and sample.box_reachable and not sample.is_local_fallback) else "Gateway"

        if st == HealthStatus.UNKNOWN:
            lan_state, lan_badge = "neutral", "Prüfe…"
        elif st == HealthStatus.LAN_ERROR or not h.lan_ok:
            lan_state, lan_badge = "lan_err", "Problem"
        elif h.lan_loss_pct > 0.0:
            lan_state, lan_badge = "warn", f"Verlust {h.lan_loss_pct:.0f} %"
        else:
            lan_state, lan_badge = "ok", "OK"

        self.card_lan.set_state(lan_state, lan_badge)
        self.card_lan.lbl_main.setText(lan_rtt if h.lan_ping_ms is not None else ("OK" if lan_state == "ok" else "Offline"))
        self.lbl_stage_lan.setText(f"{gw_prefix}: {gw_txt}{lan_loss}")
        self.card_lan.lbl_hint.setText(router_state)

        # --- Stage 2: Internet (IPv4 & IPv6) ---
        v4_ok, v4_tot = h.ipv4_quorum
        if v4_tot > 0:
            v4_rtt = f" ({h.ipv4_ms:.0f} ms)" if (h.ipv4_ok and h.ipv4_ms is not None) else ""
            v4_txt = f"IPv4 {v4_ok}/{v4_tot}{v4_rtt}" if h.ipv4_ok else f"IPv4 Fehler (0/{v4_tot})"
        else:
            v4_txt = "IPv4 ausstehend"

        v6_ok, v6_tot = h.ipv6_quorum
        if v6_tot > 0:
            v6_rtt = f" ({h.ipv6_ms:.0f} ms)" if (h.ipv6_ok and h.ipv6_ms is not None) else ""
            v6_txt = f"IPv6 {v6_ok}/{v6_tot}{v6_rtt}" if h.ipv6_ok else f"IPv6 Fehler (0/{v6_tot})"
        elif self.config.health_ip_mode == "ipv4_only":
            v6_txt = "IPv6 deaktiviert"
        else:
            v6_txt = "IPv6 nicht aktiv"

        portal_txt = " • Captive Portal erkannt!" if h.captive_portal_detected else ""
        if st == HealthStatus.UNKNOWN:
            inet_state, inet_badge, inet_main = "neutral", "Prüfe…", "Prüfe…"
        elif st in (HealthStatus.OFFLINE, HealthStatus.ZOMBIE_WAN):
            inet_state = "error"
            inet_badge = "Captive Portal" if h.captive_portal_detected else "Offline"
            inet_main = "Nicht erreichbar"
        elif h.ipv4_ok is False and h.ipv6_ok is True:
            inet_state, inet_badge, inet_main = "warn", "Nur IPv6", "IPv4 ✕  •  IPv6 ✓"
        elif h.ipv4_ok is True and h.ipv6_ok is False and v6_tot > 0:
            inet_state, inet_badge, inet_main = "warn", "Nur IPv4", "IPv4 ✓  •  IPv6 ✕"
        elif h.ipv4_ok is True and h.ipv6_ok is True:
            inet_state, inet_badge, inet_main = "ok", "IPv4 & IPv6 OK", "IPv4 ✓  •  IPv6 ✓"
        elif h.ipv4_ok is True:
            inet_state, inet_badge, inet_main = "ok", "IPv4 OK", "IPv4 ✓"
        else:
            inet_state, inet_badge, inet_main = "neutral", "Ausstehend", "-"

        self.card_https.set_state(inet_state, inet_badge)
        self.card_https.lbl_main.setText(inet_main)
        self.lbl_stage_https.setText(f"{v4_txt}  •  {v6_txt}{portal_txt}")
        self.card_https.lbl_hint.setText("Prüfserver: Cloudflare & Google (HTTPS)")

        # --- Stage 3: DNS (Uncached) ---
        dns_thresh = h.dns_warn_ms if h.dns_warn_ms > 0 else HealthEvaluator.dns_warn_threshold(nm)
        dns_warn_soft = 250.0 if nm in ("remote", "vpn") else 100.0
        if not self.config.enable_dns_monitor:
            dns_state, dns_badge, dns_main = "neutral", "Aus", "Deaktiviert"
            dns_detail = "DNS-Überwachung deaktiviert"
            dns_hint = "In den Diagnose-Einstellungen aktivierbar"
            self.bar_dns.set_metrics(None, threshold=dns_thresh, state="neutral")
        elif not self.config.health_uncached_dns:
            d_ip = sample.active_dns_ip or "-"
            d_ms = f"{sample.dns_ms:.1f} ms".replace(".", ",") if sample.dns_ms is not None else "n/a"
            dns_state = "warn" if (sample.dns_ms is not None and sample.dns_ms > dns_warn_soft) else ("ok" if sample.dns_ms is not None else "neutral")
            dns_badge = "Langsam" if dns_state == "warn" else ("OK" if dns_state == "ok" else "n/a")
            dns_main = d_ms
            dns_detail = f"Server {d_ip} • Standard-Check"
            dns_hint = f"Grenze: {dns_thresh:.0f} ms"
            self.bar_dns.set_metrics(sample.dns_ms, threshold=dns_thresh, state=dns_state)
        elif h.dns_ok is None:
            dns_state, dns_badge, dns_main = "neutral", "Prüfe…", "…"
            dns_detail = "Warte auf erste DNS-Prüfung…"
            dns_hint = "Direktabfrage ohne Zwischenspeicher"
            self.bar_dns.set_metrics(None, threshold=dns_thresh, state="neutral")
        elif h.dns_ok:
            d_ms = f"{h.dns_ms:.1f} ms".replace(".", ",") if h.dns_ms is not None else "-"
            if h.dns_ms is not None and h.dns_ms > dns_thresh:
                dns_state, dns_badge = "warn", "Langsam"
            elif h.dns_ms is not None and h.dns_ms > dns_warn_soft:
                dns_state, dns_badge = "warn", "Erhöht"
            else:
                dns_state, dns_badge = "ok", "OK"
            dns_main = d_ms
            dns_detail = f"Server {h.dns_ip or '-'} • Grenze: {dns_thresh:.0f} ms"
            dns_hint = "Direkte Abfrage ohne Zwischenspeicher (Cache)"
            self.bar_dns.set_metrics(h.dns_ms, threshold=dns_thresh, state=dns_state)
        else:
            d_err = _format_dns_error(h.dns_error)
            dns_state, dns_badge, dns_main = "dns_err", "Gestört", d_err
            dns_detail = f"Server {h.dns_ip or '-'} • Gestört ({d_err})"
            dns_hint = "Namensauflösung fehlgeschlagen"
            self.bar_dns.set_metrics(dns_thresh * 1.25, threshold=dns_thresh, state="dns_err")

        self.card_dns.set_state(dns_state, dns_badge)
        self.card_dns.lbl_main.setText(dns_main)
        self.lbl_stage_dns.setText(dns_detail)
        self.card_dns.lbl_hint.setText(dns_hint)

        # --- Stage 4: Quality (Live 15s + Threshold Bars) ---
        p85_s = f"{h.wan_p95_ms:.0f} ms" if h.wan_p95_ms is not None else "-"
        jit_s = f"{h.wan_jitter_ms:.1f} ms".replace(".", ",")
        loss_s = f"{h.wan_loss_pct:.0f} %"
        p95_lim = h.p95_warn_ms
        jit_lim = h.jitter_warn_ms

        ping_over = p95_lim is not None and h.wan_p95_ms is not None and h.wan_p95_ms > p95_lim
        jit_over = jit_lim is not None and h.wan_jitter_ms > jit_lim
        loss_high = h.wan_loss_pct >= 20.0
        loss_warn = h.wan_loss_pct > 0.0

        ping_bar_state = "warn" if ping_over else ("ok" if h.wan_p95_ms is not None else "neutral")
        jit_bar_state = "warn" if jit_over else ("ok" if h.wan_p95_ms is not None else "neutral")

        if h.baseline_ready and h.baseline_rtt_ms is not None:
            b_rtt_s = f"{h.baseline_rtt_ms:.0f} ms"
            b_jit_s = f"{h.baseline_jitter_ms:.1f} ms".replace(".", ",") if h.baseline_jitter_ms is not None else "-"
            p_lim_s = f" • Grenze: {p95_lim:.0f} ms" if p95_lim is not None else ""
            j_lim_s = f" • Grenze: {jit_lim:.0f} ms" if jit_lim is not None else ""
            self.lbl_ping_row.setText(f"Ping-Spitze (p85): {p85_s}  (Normal: {b_rtt_s}{p_lim_s})")
            self.lbl_jitter_row.setText(f"Schwankung (Jitter): {jit_s}  (Normal: {b_jit_s}{j_lim_s})")
        else:
            self.lbl_ping_row.setText(f"Ping-Spitze (p85): {p85_s}  (Normalwert lernt…)")
            self.lbl_jitter_row.setText(f"Schwankung (Jitter): {jit_s}  (Normalwert lernt…)")

        self.bar_ping.set_metrics(h.wan_p95_ms, threshold=p95_lim, baseline=h.baseline_rtt_ms, state=ping_bar_state)
        self.bar_jitter.set_metrics(h.wan_jitter_ms, threshold=jit_lim, baseline=h.baseline_jitter_ms, state=jit_bar_state)

        if st == HealthStatus.UNKNOWN:
            qual_state, qual_badge = "neutral", "Prüfe…"
        elif loss_high or st in (HealthStatus.OFFLINE, HealthStatus.ZOMBIE_WAN):
            qual_state, qual_badge = "error", f"Verlust {loss_s}" if loss_high else "Offline"
        elif ping_over and jit_over:
            qual_state, qual_badge = "warn", "Latenz & Jitter"
        elif ping_over:
            qual_state, qual_badge = "warn", "Hohe Latenz"
        elif jit_over:
            qual_state, qual_badge = "warn", "Hoher Jitter"
        elif loss_warn:
            qual_state, qual_badge = "warn", f"Verlust {loss_s}"
        else:
            qual_state, qual_badge = "ok", "Stabil"

        self.card_quality.set_state(qual_state, qual_badge)
        load_s = f"↓ {down_pct:.0f} % • ↑ {up_pct:.0f} %".replace(".", ",")
        self.lbl_stage_quality.setText(f"Paketverlust: {loss_s}  •  Auslastung: {load_s}")
        self.card_quality.lbl_hint.setText(
            "Weißer Strich = Normalwert • Gelber Strich = Warnschwelle"
            if h.baseline_ready
            else "Normalwert wird bei geringer Auslastung automatisch gelernt (~15 s)"
        )

        # --- Update Connection Pipeline Bar ---
        self.pipeline_bar.set_states(
            lan_state,
            inet_state,
            dns_state,
            qual_state,
            tooltips=(
                f"Gateway {gw_txt}: {lan_rtt} ({lan_badge})",
                f"Internet: {v4_txt} • {v6_txt}",
                f"DNS: {dns_main} ({dns_badge})",
                f"Qualität: Ping p85 {p85_s}, Jitter {jit_s}, Verlust {loss_s}",
            ),
        )

        # --- Advice & Tips ---
        headline, bullets = build_health_advice(sample)
        self.lbl_advice_headline.setText(headline)
        html_bullets = "<br>".join(f"• {html.escape(line)}" for line in bullets)
        self.lbl_advice_body.setText(html_bullets)
