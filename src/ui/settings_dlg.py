"""Settings dialog for configuring the TrafficBox Widget."""

from __future__ import annotations

import platform
import sys
from typing import Callable
import urllib.request

from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt, QThread, QTimer, QUrl, Signal, qVersion
from PySide6.QtGui import (
    QCloseEvent,
    QDesktopServices,
    QHideEvent,
    QIcon,
    QPalette,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src import __version__
from src.api.fritz_monitor import FritzGuestMonitorClient
from src.api.ping_history import PingHistoryStore
from src.api.upnp_client import FritzUpnpClient
from src.autostart import is_autostart_enabled, set_autostart
from src.config import AppConfig, get_app_dir, get_config_dir
from src.logger import (
    build_github_issue_url,
    collect_diagnostics_report,
    get_log_dir,
    set_debug_logging,
)
from src.ui.color_picker import ColorButton, ModernColorPickerPopup, THEMES, make_swatch_icon
from src.ui.icons import create_ui_icon
from src.ui.tray import create_router_icon
from src.updater import (
    UpdateError,
    UpdateInfo,
    can_self_update,
    check_for_update,
    perform_update,
)


class _UpdateCheckWorker(QObject):
    """Background worker that queries GitHub Releases without blocking the UI."""

    finished = Signal(object)
    failed = Signal(str)

    def run(self) -> None:
        try:
            info = check_for_update(__version__)
        except UpdateError as exc:
            self.failed.emit(str(exc))
            return
        except Exception as exc:
            self.failed.emit(f"Unerwarteter Fehler bei der Update-Prüfung: {exc}")
            return
        self.finished.emit(info)


class _UpdateApplyWorker(QObject):
    """Background worker that downloads, verifies SHA256, and stages/applies the update."""

    progress = Signal(str, int, int)
    finished = Signal()
    failed = Signal(str)

    def __init__(self, info: UpdateInfo) -> None:
        super().__init__()
        self._info = info

    def run(self) -> None:
        try:
            perform_update(
                self._info,
                progress_cb=lambda stage, done, total: self.progress.emit(stage, done, total),
            )
        except UpdateError as exc:
            self.failed.emit(str(exc))
            return
        except Exception as exc:
            self.failed.emit(f"Update fehlgeschlagen: {exc}")
            return
        self.finished.emit()


class SettingsDialog(QDialog):
    """Comprehensive settings window for TrafficBox with modern tabs."""

    GITHUB_REPO_URL = "https://github.com/WhiteSephi/traffic-box"
    GITHUB_RELEASES_URL = "https://github.com/WhiteSephi/traffic-box/releases"
    GITHUB_ISSUES_URL = "https://github.com/WhiteSephi/traffic-box/issues"

    TAB_GENERAL = 0
    TAB_FRITZBOX = 1
    TAB_DISPLAY = 2
    TAB_NETWORK = 3
    TAB_ABOUT = 4

    def __init__(
        self,
        config: AppConfig,
        on_apply: Callable[[], None],
        parent: QWidget | None = None,
        initial_tab: int = 0,
        on_request_quit: Callable[[], None] | None = None,
        on_open_ping_history: Callable[[], None] | None = None,
        ping_history: PingHistoryStore | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.on_apply = on_apply
        self._on_request_quit = on_request_quit
        self._on_open_ping_history = on_open_ping_history
        self._ping_history = ping_history
        self._latest_update_info: UpdateInfo | None = None
        self._update_thread: QThread | None = None
        self._update_worker: QObject | None = None

        self.setWindowTitle("TrafficBox Einstellungen")
        self.setWindowIcon(create_router_icon())
        self.setMinimumSize(600, 480)
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self._build_ui()
        self._restore_geometry()
        self._load_from_config()
        if 0 <= initial_tab < self.tabs.count():
            self.tabs.setCurrentIndex(initial_tab)

    def _restore_geometry(self) -> None:
        """Restore window position and size from config if valid on current screens."""
        cfg_w = max(600, self.config.settings_width)
        cfg_h = max(480, self.config.settings_height)
        self.resize(cfg_w, cfg_h)

        if self.config.settings_pos_x >= 0 and self.config.settings_pos_y >= 0:
            target_pt = QPoint(self.config.settings_pos_x, self.config.settings_pos_y)
            target_rect = QRect(target_pt, QSize(cfg_w, cfg_h))
            for screen in QApplication.screens():
                if screen.availableGeometry().intersects(target_rect):
                    self.move(target_pt)
                    return

        primary = QApplication.primaryScreen()
        if primary:
            avail = primary.availableGeometry()
            x = avail.x() + max(0, (avail.width() - cfg_w) // 2)
            y = avail.y() + max(0, (avail.height() - cfg_h) // 2)
            self.move(x, y)

    def _save_geometry_to_config(self) -> None:
        """Store current window geometry in config."""
        self.config.settings_pos_x = self.x()
        self.config.settings_pos_y = self.y()
        self.config.settings_width = self.width()
        self.config.settings_height = self.height()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._cleanup_update_thread()
        self._save_geometry_to_config()
        self.config.save()
        super().closeEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._save_geometry_to_config()
        super().hideEvent(event)

    def accept(self) -> None:
        self._save_geometry_to_config()
        self.config.save()
        super().accept()

    def reject(self) -> None:
        self._save_geometry_to_config()
        self.config.save()
        super().reject()

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)

        self.tabs = QTabWidget(self)
        root_layout.addWidget(self.tabs)

        # =========================================================================
        # TAB 1: Allgemein (Systemstart, Fenster & Verhalten)
        # =========================================================================
        tab_general = QWidget()
        gen_layout = QVBoxLayout(tab_general)
        gen_layout.setContentsMargins(8, 8, 8, 8)
        gen_layout.setSpacing(8)

        # Systemstart & Autostart
        sys_group = QGroupBox("Systemstart && Autostart")
        sys_form = QFormLayout(sys_group)
        sys_form.setContentsMargins(10, 10, 10, 10)
        sys_form.setVerticalSpacing(6)

        self.chk_autostart = QCheckBox("Mit dem Betriebssystem starten")
        self.chk_autostart.setToolTip(
            "Startet TrafficBox automatisch nach der Anmeldung (Windows-Registry bzw. Linux-XDG-Autostart)."
        )
        self.spin_delay = QSpinBox()
        self.spin_delay.setRange(0, 120)
        self.spin_delay.setSuffix(" Sek.")
        self.spin_delay.setToolTip(
            "Wartezeit nach dem Systemstart vor der ersten Router-Abfrage (hilfreich, falls WLAN/Netzwerk erst verbindet)."
        )

        sys_form.addRow(self.chk_autostart)
        sys_form.addRow("Startverzögerung:", self.spin_delay)
        gen_layout.addWidget(sys_group)

        # Fenster & Verhalten (analog SystemBox)
        win_group = QGroupBox("Fenster && Verhalten")
        win_form = QFormLayout(win_group)
        win_form.setContentsMargins(10, 10, 10, 10)
        win_form.setVerticalSpacing(6)

        self.chk_always_on_top = QCheckBox("Immer im Vordergrund")
        self.chk_always_on_top.setToolTip("Hält das Widget dauerhaft über normalen Anwendungsfenstern sichtbar.")
        self.chk_locked_pos = QCheckBox("Widget-Position sperren")
        self.chk_locked_pos.setToolTip(
            "Verhindert versehentliches Verschieben per Maus und blendet den Größen-Anfasser aus."
        )
        self.chk_snap_edges = QCheckBox("An Bildschirmrändern einrasten")
        self.chk_snap_edges.setToolTip(
            "Richtet das Widget beim Verschieben magnetisch an Bildschirmrändern aus."
        )

        win_form.addRow(self.chk_always_on_top)
        win_form.addRow(self.chk_locked_pos)
        win_form.addRow(self.chk_snap_edges)
        gen_layout.addWidget(win_group)

        # Diagnose & Ordner
        diag_group = QGroupBox("Diagnose && Ordner")
        diag_layout = QVBoxLayout(diag_group)
        diag_layout.setContentsMargins(10, 10, 10, 10)
        diag_layout.setSpacing(6)

        self.chk_debug_logging = QCheckBox("Erweitertes Debug-Logging aktivieren")
        self.chk_debug_logging.setToolTip(
            "Schreibt detaillierte Diagnose-Ereignisse in eine rotierende Log-Datei "
            "(max. 3 MB, ohne Passwörter, Benutzernamen oder private IP-Adressen)."
        )
        diag_layout.addWidget(self.chk_debug_logging)

        diag_btn_row = QHBoxLayout()
        diag_btn_row.setSpacing(8)
        self.btn_open_app_dir = QPushButton("📂 Programmordner")
        self.btn_open_app_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_app_dir.setToolTip(
            f"Öffnet das aktuelle Programmverzeichnis im Dateimanager ({get_app_dir()})."
        )
        self.btn_open_app_dir.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(get_app_dir())))
        )
        self.btn_open_logs = QPushButton("📂 Log-Ordner")
        self.btn_open_logs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_logs.setToolTip("Öffnet das Verzeichnis mit der lokalen Log-Datei.")
        self.btn_open_logs.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(get_log_dir())))
        )
        self.btn_copy_diag = QPushButton("📋 Diagnose-Bericht")
        self.btn_copy_diag.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_copy_diag.setToolTip(
            "Kopiert anonymisierte System-Infos und die letzten Log-Zeilen in die Zwischenablage."
        )
        self.btn_copy_diag.clicked.connect(self._copy_diagnostics_to_clipboard)
        diag_btn_row.addWidget(self.btn_open_app_dir)
        diag_btn_row.addWidget(self.btn_open_logs)
        diag_btn_row.addWidget(self.btn_copy_diag)
        diag_btn_row.addStretch(1)
        diag_layout.addLayout(diag_btn_row)

        gen_layout.addWidget(diag_group)
        gen_layout.addStretch(1)

        self.tabs.addTab(self._wrap_in_scroll(tab_general), "Allgemein")

        # =========================================================================
        # TAB 2: FRITZ!Box (Verbindung & Login)
        # =========================================================================
        tab_fritz = QWidget()
        fritz_layout = QVBoxLayout(tab_fritz)
        fritz_layout.setContentsMargins(8, 8, 8, 8)
        fritz_layout.setSpacing(8)

        # Verbindungsparameter
        conn_group = QGroupBox("Verbindungsparameter (UPnP)")
        conn_form = QFormLayout(conn_group)
        conn_form.setContentsMargins(10, 10, 10, 10)
        conn_form.setVerticalSpacing(6)

        self.txt_host = QLineEdit()
        self.txt_host.setPlaceholderText("z. B. fritz.box oder 192.168.178.1")
        self.txt_host.setToolTip(
            "Hostname oder IP-Adresse der FRITZ!Box (z. B. fritz.box oder 192.168.178.1)."
        )
        self.spin_port = QSpinBox()
        self.spin_port.setRange(1, 65535)
        self.spin_port.setToolTip(
            "UPnP-SOAP-Port der FRITZ!Box für Live-Raten und Verbindungsstatus (Standard: 49000)."
        )
        self.spin_refresh = QSpinBox()
        self.spin_refresh.setRange(1, 60)
        self.spin_refresh.setSuffix(" Sek.")
        self.spin_refresh.setToolTip("Abfrageintervall für Live-Traffic und Ping (Standard: 1 Sekunde).")

        conn_form.addRow("Fritz!Box Name/IP:", self.txt_host)

        row_nums = QHBoxLayout()
        row_nums.addWidget(QLabel("UPnP Port:"))
        row_nums.addWidget(self.spin_port)
        row_nums.addSpacing(16)
        row_nums.addWidget(QLabel("Aktualisierung:"))
        row_nums.addWidget(self.spin_refresh)
        row_nums.addStretch(1)
        conn_form.addRow(row_nums)
        fritz_layout.addWidget(conn_group)

        # Fritz!OS Login
        login_group = QGroupBox("Fritz!OS Login (für Online-Zähler && Gäste-WLAN)")
        login_form = QFormLayout(login_group)
        login_form.setContentsMargins(10, 10, 10, 10)
        login_form.setVerticalSpacing(6)

        self.chk_guest = QCheckBox("Fritz!OS Login aktivieren")
        self.chk_guest.setToolTip(
            "Ermöglicht das Auslesen der Online-Zähler (Heute/Woche/Monat) und der Gäste-WLAN-Auslastung."
        )
        self.chk_guest.toggled.connect(self._on_guest_toggled)
        self.txt_user = QLineEdit()
        self.txt_user.setPlaceholderText("Optional (leer lassen für Standard-Benutzer)")
        self.txt_user.setToolTip(
            "Optionaler FRITZ!Box-Benutzername (leer lassen, wenn nur ein allgemeines Gerätepasswort genutzt wird)."
        )
        self.txt_pass = QLineEdit()
        self.txt_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.txt_pass.setPlaceholderText("Fritz!Box Passwort")
        self.txt_pass.setToolTip(
            "FRITZ!Box-Passwort; wird lokal geschützt gespeichert (Windows DPAPI bzw. verschlüsselt mit 0600-Rechten)."
        )

        self.lbl_bound_box = QLabel("")
        self.lbl_bound_box.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_bound_box.setWordWrap(True)
        self.lbl_bound_box.setStyleSheet("color: #8E9297; font-size: 8.5pt;")

        self.btn_test_conn = QPushButton(" Verbindung && Login testen")
        self.btn_test_conn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_test_conn.setToolTip(
            "Prüft UPnP-Erreichbarkeit, Heim-Router-Bindung (UDN) und – falls aktiviert – den Fritz!OS-Login."
        )
        self.btn_test_conn.clicked.connect(self._on_test_connection)
        self.lbl_test_result = QLabel("")
        self.lbl_test_result.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_test_result.setWordWrap(True)
        self.lbl_test_result.setVisible(False)

        box_label_row = QHBoxLayout()
        lbl_box_title = QLabel("Heim-Router Bindung:")
        lbl_box_title.setStyleSheet("font-weight: bold; color: #E0E4E8; font-size: 8.5pt;")
        tooltip_binding = (
            "Schützt dein Passwort: Das Widget sendet Zugangsdaten ausschließlich an deinen "
            "persönlichen Heim-Router. In fremden WLAN-Netzen (z. B. Büro, Hotel) wird der Login "
            "automatisch blockiert."
        )
        lbl_box_title.setToolTip(tooltip_binding)
        self.lbl_bound_box.setToolTip(tooltip_binding)
        box_label_row.addWidget(lbl_box_title)
        box_label_row.addWidget(self.lbl_bound_box, 1)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self.btn_test_conn)
        btn_row.addStretch(1)

        login_form.addRow(self.chk_guest)
        login_form.addRow("Fritz!Box Benutzer:", self.txt_user)
        login_form.addRow("Fritz!Box Passwort:", self.txt_pass)
        login_form.addRow(box_label_row)
        login_form.addRow(btn_row)
        login_form.addRow(self.lbl_test_result)
        fritz_layout.addWidget(login_group)
        fritz_layout.addStretch(1)

        self.tabs.addTab(self._wrap_in_scroll(tab_fritz), "FRITZ!Box")

        # =========================================================================
        # TAB 3: Anzeige (Segment-Umschalter: Darstellung & Layout | Themes & Farben)
        # =========================================================================
        tab_display = QWidget()
        disp_layout = QVBoxLayout(tab_display)
        disp_layout.setContentsMargins(8, 8, 8, 8)
        disp_layout.setSpacing(8)

        # Globale Darstellung (Skalierung & Deckkraft)
        ui_scale_group = QGroupBox("Globale Darstellung")
        ui_scale_form = QFormLayout(ui_scale_group)
        ui_scale_form.setContentsMargins(10, 10, 10, 10)
        ui_scale_form.setVerticalSpacing(6)

        scale_row = QHBoxLayout()
        # Slider works in discrete 5% steps (14..60 -> 70%..300%)
        self.slider_ui_scale = QSlider(Qt.Orientation.Horizontal)
        self.slider_ui_scale.setRange(14, 60)
        self.slider_ui_scale.setSingleStep(1)
        self.slider_ui_scale.setPageStep(5)
        self.slider_ui_scale.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.slider_ui_scale.setTickInterval(5)
        self.slider_ui_scale.setToolTip(
            "Globale Schrift- und Widget-Größe in Prozent (70–300 % in 5 %-Schritten)."
        )

        self.spin_ui_scale = QSpinBox()
        self.spin_ui_scale.setRange(70, 300)
        self.spin_ui_scale.setSingleStep(5)
        self.spin_ui_scale.setSuffix("%")
        self.spin_ui_scale.setToolTip(
            "Globale Schrift- und Widget-Größe in Prozent (70–300 % in 5 %-Schritten)."
        )

        self.slider_ui_scale.valueChanged.connect(
            lambda val: self.spin_ui_scale.setValue(val * 5)
        )
        self.spin_ui_scale.valueChanged.connect(
            lambda val: self.slider_ui_scale.setValue(max(14, min(60, int(round(val / 5.0)))))
        )

        btn_scale_100 = QPushButton("100% (Standard)")
        btn_scale_100.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_scale_100.setToolTip("Setzt die globale UI-Skalierung auf 100 % zurück.")
        btn_scale_100.clicked.connect(lambda: self.spin_ui_scale.setValue(100))

        scale_row.addWidget(self.slider_ui_scale, 1)
        scale_row.addWidget(self.spin_ui_scale, 0)
        scale_row.addWidget(btn_scale_100, 0)

        ui_scale_form.addRow("UI-Skalierung:", scale_row)

        opacity_row = QHBoxLayout()
        self.slider_opacity = QSlider(Qt.Orientation.Horizontal)
        self.slider_opacity.setRange(25, 100)
        self.slider_opacity.setToolTip("Hintergrund-Transparenz des Widgets (25–100 %).")
        self.lbl_opacity_val = QLabel("85%")
        self.slider_opacity.valueChanged.connect(
            lambda v: self.lbl_opacity_val.setText(f"{v}%")
        )
        opacity_row.addWidget(self.slider_opacity, 1)
        opacity_row.addWidget(self.lbl_opacity_val)
        ui_scale_form.addRow("Deckkraft:", opacity_row)

        lbl_scale_hint = QLabel(
            "Skaliert Schrift, Buttons, Status-Anzeigen und Zähler für hochauflösende Bildschirme."
        )
        lbl_scale_hint.setStyleSheet("color: #8E9297; font-size: 8.5pt;")
        lbl_scale_hint.setWordWrap(True)
        ui_scale_form.addRow(lbl_scale_hint)
        disp_layout.addWidget(ui_scale_group)

        # Skalierung & Leitungskapazität
        scale_group = QGroupBox("Graph-Skalierung && Leitungskapazität")
        scale_form = QFormLayout(scale_group)
        scale_form.setContentsMargins(10, 10, 10, 10)
        scale_form.setVerticalSpacing(6)

        self.cmb_scale_mode = QComboBox()
        self.cmb_scale_mode.addItem("Wurzel-Skala (Smart)", "sqrt")
        self.cmb_scale_mode.addItem("Dynamisch (Auto-Peak)", "dynamic")
        self.cmb_scale_mode.addItem("Fix auf Leitungskapazität", "fixed")
        self.cmb_scale_mode.setToolTip(
            "Wurzel-Skala: macht kleine und große Raten gleichzeitig sichtbar.\n"
            "Dynamisch: skaliert auf den aktuellen Peak im Zeitfenster.\n"
            "Fix: 100 % Graphhöhe entspricht der Leitungskapazität."
        )

        self.chk_auto_link = QCheckBox("Leitungskapazität automatisch per UPnP lesen")
        self.chk_auto_link.setToolTip(
            "Liest die maximale Down-/Upload-Bandbreite direkt von der FRITZ!Box aus (bei Lokal-Fallback wird dynamisch skaliert)."
        )
        self.chk_auto_link.toggled.connect(self._on_auto_link_toggled)

        self.spin_max_down = QDoubleSpinBox()
        self.spin_max_down.setRange(1.0, 10000.0)
        self.spin_max_down.setDecimals(1)
        self.spin_max_down.setSuffix(" Mbit/s")
        self.spin_max_down.setToolTip(
            "Manuelle Download-Kapazität für Auslastungsbalken und Fix-Skalierung (bei Auto-Erkennung deaktiviert)."
        )

        self.spin_max_up = QDoubleSpinBox()
        self.spin_max_up.setRange(0.5, 10000.0)
        self.spin_max_up.setDecimals(1)
        self.spin_max_up.setSuffix(" Mbit/s")
        self.spin_max_up.setToolTip(
            "Manuelle Upload-Kapazität für Auslastungsbalken und Fix-Skalierung (bei Auto-Erkennung deaktiviert)."
        )

        scale_form.addRow("Skalierungs-Modus:", self.cmb_scale_mode)
        scale_form.addRow(self.chk_auto_link)
        scale_form.addRow("Max. Download (Manuell):", self.spin_max_down)
        scale_form.addRow("Max. Upload (Manuell):", self.spin_max_up)
        disp_layout.addWidget(scale_group)

        # Raten & Graphen-Darstellung
        rates_group = QGroupBox("Raten- && Graphen-Darstellung")
        rates_grid = QGridLayout(rates_group)
        rates_grid.setContentsMargins(10, 10, 10, 10)
        rates_grid.setVerticalSpacing(6)

        self.chk_compact = QCheckBox("Kompakt-Modus")
        self.chk_compact.setToolTip("Blendet den Graphen aus und zeigt nur Live-Raten und Status-Anzeigen.")
        self.chk_graph_only = QCheckBox("Nur-Graph-Modus")
        self.chk_graph_only.setToolTip("Blendet die oberen Raten-Zahlen aus und maximiert die Fläche für den Live-Graph.")
        self.chk_switch_up_down = QCheckBox("Download oben / Upload unten")
        self.chk_switch_up_down.setToolTip("Legt die Reihenfolge der beiden Traffic-Graphen fest (aus = Upload oben).")
        self.chk_show_bits = QCheckBox("Als Bit/s anzeigen")
        self.chk_show_bits.setToolTip("Zeigt Geschwindigkeiten in kbit/s bzw. Mbit/s statt in kB/s bzw. MB/s an.")
        self.chk_show_peak = QCheckBox("Peak-Rate anzeigen")
        self.chk_show_peak.setToolTip("Zeigt unter den Live-Raten zusätzlich den höchsten Wert im sichtbaren Zeitfenster an.")
        self.chk_show_guest_meta = QCheckBox("Gäste-WLAN-Rate anzeigen")
        self.chk_show_guest_meta.setToolTip(
            "Zeigt den aktuellen Gäste-WLAN-Anteil direkt unter den Haupt-Raten an (benötigt Fritz!OS Login)."
        )
        self.chk_session_totals = QCheckBox("Footer-Zähler:")
        self.chk_session_totals.setToolTip("Blendet den ausgewählten Datenvolumen-Zähler unten im Footer ein.")

        self.chk_compact.toggled.connect(
            lambda chk: self.chk_graph_only.setChecked(False) if chk else None
        )
        self.chk_graph_only.toggled.connect(
            lambda chk: self.chk_compact.setChecked(False) if chk else None
        )

        self.cmb_footer_mode = QComboBox()
        self.cmb_footer_mode.setToolTip(
            "Zeitraum für den Volumen-Zähler im Footer („Seit Widget-Start“ funktioniert auch ohne Fritz!OS Login)."
        )
        self.cmb_footer_mode.addItem("Heute (Fritz!Box Online-Zähler)", "today")
        self.cmb_footer_mode.addItem("Gestern (Fritz!Box Online-Zähler)", "yesterday")
        self.cmb_footer_mode.addItem("Aktuelle Woche (Fritz!Box Online-Zähler)", "week")
        self.cmb_footer_mode.addItem("Aktueller Monat (Fritz!Box Online-Zähler)", "month")
        self.cmb_footer_mode.addItem("Vormonat (Fritz!Box Online-Zähler)", "last_month")
        self.cmb_footer_mode.addItem("Seit Widget-Start (ohne Login)", "session")

        rates_grid.addWidget(self.chk_compact, 0, 0)
        rates_grid.addWidget(self.chk_graph_only, 0, 1)
        rates_grid.addWidget(self.chk_switch_up_down, 1, 0)
        rates_grid.addWidget(self.chk_show_bits, 1, 1)
        rates_grid.addWidget(self.chk_show_peak, 2, 0)
        rates_grid.addWidget(self.chk_show_guest_meta, 2, 1)

        footer_row = QHBoxLayout()
        footer_row.addWidget(self.chk_session_totals)
        footer_row.addWidget(self.cmb_footer_mode, 1)
        rates_grid.addLayout(footer_row, 3, 0, 1, 2)
        disp_layout.addWidget(rates_group)
        disp_layout.addStretch(1)

        # Container für Tab 3 ("Anzeige") mit Segment-Bar analog SystemBox
        tab_display_container = QWidget()
        disp_container_layout = QVBoxLayout(tab_display_container)
        disp_container_layout.setContentsMargins(0, 8, 0, 0)
        disp_container_layout.setSpacing(4)

        seg_row = QHBoxLayout()
        seg_row.setContentsMargins(9, 0, 9, 0)

        seg_bar = QFrame()
        seg_bar.setObjectName("displaySegmentBar")
        seg_layout = QHBoxLayout(seg_bar)
        seg_layout.setContentsMargins(3, 3, 3, 3)
        seg_layout.setSpacing(3)

        self.btn_sub_display = QPushButton("Darstellung && Layout")
        self.btn_sub_display.setCheckable(True)
        self.btn_sub_display.setChecked(True)
        self.btn_sub_display.setMinimumWidth(165)
        self.btn_sub_display.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_sub_theme = QPushButton("Themes && Farben")
        self.btn_sub_theme.setCheckable(True)
        self.btn_sub_theme.setMinimumWidth(165)
        self.btn_sub_theme.setCursor(Qt.CursorShape.PointingHandCursor)

        self._display_seg_group = QButtonGroup(self)
        self._display_seg_group.setExclusive(True)
        self._display_seg_group.addButton(self.btn_sub_display, 0)
        self._display_seg_group.addButton(self.btn_sub_theme, 1)
        self._display_seg_group.idClicked.connect(self._set_display_subpage)

        seg_layout.addWidget(self.btn_sub_display)
        seg_layout.addWidget(self.btn_sub_theme)
        self._style_display_segment_bar(seg_bar)

        seg_row.addWidget(seg_bar)
        seg_row.addStretch(1)
        disp_container_layout.addLayout(seg_row)

        self.display_stack = QStackedWidget()
        self.display_stack.addWidget(self._wrap_in_scroll(tab_display))

        # Subpage 2: Themes & Farben (wird unten befüllt und hinzugefügt)
        tab_colors = QWidget()
        self.display_stack.addWidget(self._wrap_in_scroll(tab_colors))
        disp_container_layout.addWidget(self.display_stack, 1)

        self.tabs.addTab(tab_display_container, "Anzeige")

        # =========================================================================
        # TAB 4: Netzwerk (Segment-Bar: PC-Traffic & Diagnose | Ping & Langzeitstatistik)
        # =========================================================================
        tab_net_diag = QWidget()
        net_layout = QVBoxLayout(tab_net_diag)
        net_layout.setContentsMargins(8, 8, 8, 8)
        net_layout.setSpacing(8)

        # Local Device Group
        pc_group = QGroupBox("Lokales Gerät (Eigener PC-Traffic Anteil)")
        pc_layout = QVBoxLayout(pc_group)
        pc_layout.setContentsMargins(10, 10, 10, 10)
        self.chk_local_fallback = QCheckBox("Lokalen Traffic als Fallback nutzen")
        self.chk_local_fallback.setToolTip(
            "Misst automatisch den lokalen Netzwerkadapter des PCs, wenn keine FRITZ!Box erreichbar ist (z. B. unterwegs)."
        )
        self.chk_local_pc = QCheckBox("Eigenen PC-Traffic überwachen")
        self.chk_local_pc.setToolTip(
            "Ermittelt den Anteil dieses PCs am gesamten Router-Traffic (Windows iphlpapi / Linux /proc/net/dev)."
        )
        self.chk_pc_in_graph = QCheckBox("Anteil im Graphen einfärben")
        self.chk_pc_in_graph.setToolTip(
            "Zeichnet den Traffic dieses PCs als abgedunkelte Fläche innerhalb des Gesamt-Graphen ein."
        )
        self.chk_pc_in_header = QCheckBox("Eigene Rate im Header anzeigen")
        self.chk_pc_in_header.setToolTip(
            "Zeigt die aktuelle Rate dieses PCs als zusätzliche Textzeile unter den Haupt-Raten an."
        )
        self.chk_local_pc.toggled.connect(self._on_local_pc_toggled)

        pc_layout.addWidget(self.chk_local_fallback)
        pc_layout.addWidget(self.chk_local_pc)
        pc_sub_layout = QVBoxLayout()
        pc_sub_layout.setContentsMargins(20, 2, 0, 0)
        pc_sub_layout.setSpacing(5)
        pc_sub_layout.addWidget(self.chk_pc_in_graph)
        pc_sub_layout.addWidget(self.chk_pc_in_header)
        pc_layout.addLayout(pc_sub_layout)
        net_layout.addWidget(pc_group)

        # Internet-Diagnose & Erreichbarkeit
        diag_group = QGroupBox("Internet-Erreichbarkeit && DNS")
        diag_form = QFormLayout(diag_group)
        diag_form.setContentsMargins(10, 10, 10, 10)
        diag_form.setVerticalSpacing(6)

        self.chk_wan_pill = QCheckBox("Internet-Status im Footer anzeigen")
        self.chk_wan_pill.setToolTip(
            "Zeigt den Verbindungsstatus links im Footer an (Klick öffnet Diagnose-Details)."
        )
        self.chk_dns_pill = QCheckBox("System-DNS überwachen")
        self.chk_dns_pill.setToolTip(
            "Misst die Antwortzeit des aktiven System-DNS und zeigt sie rechts im Footer an."
        )

        self.chk_internet_health = QCheckBox("Aktive Internet-Erreichbarkeit prüfen")
        self.chk_internet_health.setToolTip(
            "Prüft HTTPS-Verbindung, Router-Ping und Latenz-Normalwert — erkennt Ausfälle und DNS-Störungen."
        )
        self.chk_internet_health.toggled.connect(self._on_internet_health_toggled)

        self.cmb_health_ip_mode = QComboBox()
        self.cmb_health_ip_mode.addItem("Automatisch (IPv4 + IPv6 falls verfügbar)", "auto")
        self.cmb_health_ip_mode.addItem("Nur IPv4 prüfen", "ipv4_only")
        self.cmb_health_ip_mode.addItem("Dual-Stack erzwingen (IPv4 & IPv6)", "dual_stack")
        self.cmb_health_ip_mode.setToolTip(
            "Automatisch: prüft IPv4 und zusätzlich IPv6, falls verfügbar.\n"
            "Nur IPv4 / Dual-Stack: erzwingt die jeweilige Prüfung."
        )

        self.spin_health_interval = QSpinBox()
        self.spin_health_interval.setRange(10, 120)
        self.spin_health_interval.setSuffix(" Sek.")
        self.spin_health_interval.setToolTip(
            "Prüfintervall im Normalbetrieb (schaltet bei Störungen auf 5-Sekunden-Schnellprüfung um)."
        )

        self.chk_health_uncached_dns = QCheckBox("Direkte DNS-Prüfung (ohne Cache)")
        self.chk_health_uncached_dns.setToolTip(
            "Umgeht lokale DNS-Caches per Zufalls-Subdomain und reduziert DNS-Anfragen im Normalbetrieb."
        )

        diag_form.addRow("", self.chk_wan_pill)
        diag_form.addRow("", self.chk_dns_pill)
        diag_form.addRow("", self.chk_internet_health)
        diag_form.addRow("IP-Protokollmodus:", self.cmb_health_ip_mode)
        diag_form.addRow("Prüfintervall (Normal):", self.spin_health_interval)
        diag_form.addRow("", self.chk_health_uncached_dns)
        net_layout.addWidget(diag_group)
        net_layout.addStretch(1)

        # Subpage 2: Ping & Langzeitstatistik
        tab_net_ping = QWidget()
        ping_layout = QVBoxLayout(tab_net_ping)
        ping_layout.setContentsMargins(8, 8, 8, 8)
        ping_layout.setSpacing(8)

        ping_live_group = QGroupBox("Live-Ping && Jitter")
        ping_live_form = QFormLayout(ping_live_group)
        ping_live_form.setContentsMargins(10, 10, 10, 10)
        ping_live_form.setVerticalSpacing(6)

        self.chk_ping_graph = QCheckBox("Ping- && Jitter-Graph anzeigen")
        self.chk_ping_graph.setToolTip(
            "Zeichnet unterhalb der Traffic-Graphen eine Echtzeit-Kurve für Latenz, Jitter und Paketverlust."
        )
        self.cmb_ping_endpoint = QComboBox()
        self.cmb_ping_endpoint.setEditable(True)
        self.cmb_ping_endpoint.addItems(["1.1.1.1", "8.8.8.8", "9.9.9.9", "heise.de", "google.com"])
        self.cmb_ping_endpoint.setToolTip(
            "Ziel-IP oder Hostname für die sekündliche ICMP-/TCP-Latenzmessung (Standard: 1.1.1.1)."
        )
        ping_live_form.addRow("", self.chk_ping_graph)
        ping_live_form.addRow("Ping-Ziel (Endpoint):", self.cmb_ping_endpoint)
        ping_layout.addWidget(ping_live_group)

        history_group = QGroupBox("Langzeitstatistik (SQLite-Archiv)")
        history_form = QFormLayout(history_group)
        history_form.setContentsMargins(10, 10, 10, 10)
        history_form.setVerticalSpacing(6)

        self.chk_ping_history = QCheckBox("Langzeitmessung aktivieren")
        self.chk_ping_history.setToolTip(
            "Speichert Ping, Jitter, LAN-Ping, DNS-Latenz und Störungs-Chronik lokal in ping_history.db (wird erst bei Aktivierung angelegt)."
        )
        self.chk_ping_history.toggled.connect(lambda _chk: self._update_ping_history_meta())

        self.cmb_ping_history_retention = QComboBox()
        self.cmb_ping_history_retention.addItem("90 Tage", 90)
        self.cmb_ping_history_retention.addItem("1 Jahr (365 Tage)", 365)
        self.cmb_ping_history_retention.addItem("2 Jahre (730 Tage)", 730)
        self.cmb_ping_history_retention.addItem("Unbegrenzt", 0)
        self.cmb_ping_history_retention.setToolTip(
            "Steuert nur das 1-Stunden-Langzeitarchiv ab Tag 31. Die letzten 30 Tage bleiben immer im 1-Minuten-Detail."
        )

        self.lbl_ping_history_info = QLabel("")
        self.lbl_ping_history_info.setWordWrap(True)
        self.lbl_ping_history_info.setStyleSheet("color: #8E9297; font-size: 8.3pt;")

        hist_btn_row = QHBoxLayout()
        hist_btn_row.setSpacing(6)
        self.btn_open_ping_history = QPushButton("📊 Langzeitstatistik öffnen…")
        self.btn_open_ping_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_ping_history.clicked.connect(self._on_open_ping_history_clicked)
        self.btn_delete_ping_history = QPushButton("Daten löschen…")
        self.btn_delete_ping_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete_ping_history.clicked.connect(self._on_delete_ping_history_clicked)
        hist_btn_row.addWidget(self.btn_open_ping_history)
        hist_btn_row.addWidget(self.btn_delete_ping_history)
        hist_btn_row.addStretch(1)

        history_form.addRow("", self.chk_ping_history)
        history_form.addRow("Aufbewahrungsdauer:", self.cmb_ping_history_retention)
        history_form.addRow(self.lbl_ping_history_info)
        history_form.addRow(hist_btn_row)
        ping_layout.addWidget(history_group)
        ping_layout.addStretch(1)

        # Container für Tab 4 ("Netzwerk") mit Segment-Bar
        tab_net_container = QWidget()
        net_container_layout = QVBoxLayout(tab_net_container)
        net_container_layout.setContentsMargins(0, 8, 0, 0)
        net_container_layout.setSpacing(4)

        net_seg_row = QHBoxLayout()
        net_seg_row.setContentsMargins(9, 0, 9, 0)

        net_seg_bar = QFrame()
        net_seg_bar.setObjectName("displaySegmentBar")
        net_seg_layout = QHBoxLayout(net_seg_bar)
        net_seg_layout.setContentsMargins(3, 3, 3, 3)
        net_seg_layout.setSpacing(3)

        self.btn_sub_net_diag = QPushButton("PC-Traffic && Diagnose")
        self.btn_sub_net_diag.setCheckable(True)
        self.btn_sub_net_diag.setChecked(True)
        self.btn_sub_net_diag.setMinimumWidth(165)
        self.btn_sub_net_diag.setCursor(Qt.CursorShape.PointingHandCursor)

        self.btn_sub_net_ping = QPushButton("Ping && Langzeitstatistik")
        self.btn_sub_net_ping.setCheckable(True)
        self.btn_sub_net_ping.setMinimumWidth(165)
        self.btn_sub_net_ping.setCursor(Qt.CursorShape.PointingHandCursor)

        self._net_seg_group = QButtonGroup(self)
        self._net_seg_group.setExclusive(True)
        self._net_seg_group.addButton(self.btn_sub_net_diag, 0)
        self._net_seg_group.addButton(self.btn_sub_net_ping, 1)
        self._net_seg_group.idClicked.connect(self._set_network_subpage)

        net_seg_layout.addWidget(self.btn_sub_net_diag)
        net_seg_layout.addWidget(self.btn_sub_net_ping)
        self._style_display_segment_bar(net_seg_bar)

        net_seg_row.addWidget(net_seg_bar)
        net_seg_row.addStretch(1)
        net_container_layout.addLayout(net_seg_row)

        self.network_stack = QStackedWidget()
        self.network_stack.addWidget(self._wrap_in_scroll(tab_net_diag))
        self.network_stack.addWidget(self._wrap_in_scroll(tab_net_ping))
        net_container_layout.addWidget(self.network_stack, 1)

        self.tabs.addTab(tab_net_container, "Netzwerk")

        # =========================================================================
        # Subpage 2 in Anzeige: Themes & Farben (analog SystemBox)
        # =========================================================================
        col_layout = QVBoxLayout(tab_colors)
        col_layout.setContentsMargins(8, 8, 8, 8)
        col_layout.setSpacing(8)

        # Theme Schnellauswahl
        theme_group = QGroupBox("Theme-Schnellauswahl")
        theme_layout = QHBoxLayout(theme_group)
        theme_layout.setContentsMargins(10, 8, 10, 8)
        self.cmb_theme = QComboBox()
        self.cmb_theme.addItems(list(THEMES.keys()) + ["Benutzerdefiniert"])
        self.cmb_theme.setToolTip(
            "Wählt eine Farbvorlage direkt in die Farbfelder darunter. "
            "Speichern über „Übernehmen“ oder „OK“."
        )
        self.cmb_theme.activated.connect(self._apply_selected_theme)

        theme_layout.addWidget(QLabel("Vorlage:"))
        theme_layout.addWidget(self.cmb_theme, 1)
        col_layout.addWidget(theme_group)

        colors_row = QHBoxLayout()
        colors_row.setSpacing(10)

        # Traffic & Ping Graphen
        traffic_group = QGroupBox("Graphen && Signale")
        traffic_form = QFormLayout(traffic_group)
        traffic_form.setContentsMargins(10, 10, 10, 10)
        traffic_form.setVerticalSpacing(6)
        self.btn_col_down = ColorButton(self.config.download_color)
        self.btn_col_up = ColorButton(self.config.upload_color)
        self.btn_col_guest_down = ColorButton(self.config.guest_download_color)
        self.btn_col_guest_up = ColorButton(self.config.guest_upload_color)
        self.btn_col_ping = ColorButton(self.config.ping_color)
        self.btn_col_jitter = ColorButton(self.config.jitter_color)

        traffic_form.addRow("Download-Farbe:", self.btn_col_down)
        traffic_form.addRow("Upload-Farbe:", self.btn_col_up)
        traffic_form.addRow("Gäste-Download:", self.btn_col_guest_down)
        traffic_form.addRow("Gäste-Upload:", self.btn_col_guest_up)
        traffic_form.addRow("Ping-Farbe:", self.btn_col_ping)
        traffic_form.addRow("Jitter-Farbe:", self.btn_col_jitter)
        colors_row.addWidget(traffic_group)

        # Widget Design & Hintergrund
        theme_box = QGroupBox("Widget Design")
        theme_form = QFormLayout(theme_box)
        theme_form.setContentsMargins(10, 10, 10, 10)
        theme_form.setVerticalSpacing(6)
        self.btn_col_bg = ColorButton(self.config.background_color)
        self.btn_col_border = ColorButton(self.config.border_color)
        self.btn_col_grid = ColorButton(self.config.grid_color)
        self.btn_col_title = ColorButton(self.config.title_color)

        theme_form.addRow("Hintergrund:", self.btn_col_bg)
        theme_form.addRow("Rahmen:", self.btn_col_border)
        theme_form.addRow("Raster (Grid):", self.btn_col_grid)
        theme_form.addRow("Titelfarbe:", self.btn_col_title)
        colors_row.addWidget(theme_box)

        for btn_col in (
            self.btn_col_down,
            self.btn_col_up,
            self.btn_col_guest_down,
            self.btn_col_guest_up,
            self.btn_col_ping,
            self.btn_col_jitter,
            self.btn_col_bg,
            self.btn_col_border,
            self.btn_col_grid,
            self.btn_col_title,
        ):
            btn_col.color_changed.connect(self._sync_theme_dropdown_from_buttons)

        col_layout.addLayout(colors_row)
        col_layout.addStretch(1)

        # =========================================================================
        # TAB 5: Über (App-Info, Systemdiagnose, Datenschutz & Lizenz)
        # =========================================================================
        tab_about = self._build_about_tab()
        self.tabs.addTab(self._wrap_in_scroll(tab_about), "Über")

        # =========================================================================
        # Untere Aktions-Buttons
        # =========================================================================
        btn_row = QHBoxLayout()
        self.btn_reset = QPushButton("Reset (Standardwerte)")
        self.btn_reset.clicked.connect(self._reset_defaults)
        self.btn_apply = QPushButton("Übernehmen")
        self.btn_apply.clicked.connect(self._apply_changes)
        self.btn_ok = QPushButton("OK")
        self.btn_ok.setDefault(True)
        self.btn_ok.clicked.connect(self._save_and_close)
        self.btn_cancel = QPushButton("Abbrechen")
        self.btn_cancel.clicked.connect(self.reject)

        btn_row.addWidget(self.btn_reset)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_apply)
        btn_row.addWidget(self.btn_ok)
        btn_row.addWidget(self.btn_cancel)
        root_layout.addLayout(btn_row)

        self.tabs.currentChanged.connect(self._on_tab_changed)

    def _build_about_tab(self) -> QWidget:
        """Build a sleek, compact 'Über' tab that fits without any scrollbar."""
        tab_about = QWidget()
        about_layout = QVBoxLayout(tab_about)
        about_layout.setContentsMargins(10, 10, 10, 10)
        about_layout.setSpacing(10)

        # 1. Hero / App Identity Group
        hero_group = QGroupBox("Über TrafficBox")
        hero_vlayout = QVBoxLayout(hero_group)
        hero_vlayout.setContentsMargins(12, 10, 12, 10)
        hero_vlayout.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setSpacing(12)

        lbl_app_icon = QLabel()
        lbl_app_icon.setPixmap(create_router_icon(True).pixmap(QSize(36, 36)))
        lbl_app_icon.setFixedSize(38, 38)
        lbl_app_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top_row.addWidget(lbl_app_icon)

        title_col = QVBoxLayout()
        title_col.setSpacing(3)

        name_badge_row = QHBoxLayout()
        name_badge_row.setSpacing(8)
        lbl_app_name = QLabel("TrafficBox")
        lbl_app_name.setStyleSheet("font-size: 12pt; font-weight: bold;")
        self.lbl_about_version = QLabel(f"v{__version__}")
        self.lbl_about_version.setStyleSheet(
            "color: #00E5FF; background-color: rgba(0, 229, 255, 0.12); "
            "border: 1px solid rgba(0, 229, 255, 0.4); border-radius: 6px; "
            "padding: 1px 7px; font-weight: bold; font-size: 8.5pt;"
        )
        name_badge_row.addWidget(lbl_app_name)
        name_badge_row.addWidget(self.lbl_about_version)
        name_badge_row.addStretch(1)

        is_dark_pal = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        gh_col = "#E2E8F0" if is_dark_pal else "#1E293B"
        gh_pix_sm = create_ui_icon("github", gh_col, 14)

        author_row = QHBoxLayout()
        author_row.setContentsMargins(0, 0, 0, 0)
        author_row.setSpacing(5)
        lbl_gh_icon = QLabel()
        lbl_gh_icon.setPixmap(gh_pix_sm)
        lbl_gh_icon.setFixedSize(14, 14)
        self.lbl_about_author = QLabel("von <b>WhiteSephi</b>")
        self.lbl_about_author.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_about_author.setStyleSheet("color: #94A3B8; font-size: 8.5pt;")
        author_row.addWidget(lbl_gh_icon)
        author_row.addWidget(self.lbl_about_author)
        author_row.addStretch(1)

        lbl_tagline = QLabel(
            "Schlankes Live-Desktop-Widget für Router-Traffic (UPnP), PC-Anteil, Ping, Jitter & DNS."
        )
        lbl_tagline.setWordWrap(True)
        lbl_tagline.setStyleSheet("color: #8E9297; font-size: 8.5pt;")

        title_col.addLayout(name_badge_row)
        title_col.addLayout(author_row)
        title_col.addWidget(lbl_tagline)
        top_row.addLayout(title_col, 1)
        hero_vlayout.addLayout(top_row)

        # Quick Action Buttons (2x2 grid prevents horizontal clipping on narrow windows)
        links_grid = QGridLayout()
        links_grid.setSpacing(6)

        self.btn_about_github = QPushButton(" GitHub")
        self.btn_about_github.setIcon(QIcon(gh_pix_sm))
        self.btn_about_github.setIconSize(QSize(14, 14))
        self.btn_about_github.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_about_github.setToolTip(self.GITHUB_REPO_URL)
        self.btn_about_github.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(self.GITHUB_REPO_URL))
        )

        self.btn_about_releases = QPushButton("🚀 Releases")
        self.btn_about_releases.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_about_releases.setToolTip(self.GITHUB_RELEASES_URL)
        self.btn_about_releases.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(self.GITHUB_RELEASES_URL))
        )

        self.btn_about_issues = QPushButton("🐛 Fehler melden")
        self.btn_about_issues.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_about_issues.setToolTip(
            "Öffnet die GitHub-Issue-Seite (optional mit anonymisiertem Diagnose-Bericht)."
        )
        self.btn_about_issues.clicked.connect(self._on_report_bug_clicked)

        self.btn_about_config_dir = QPushButton("📂 Konfig-Ordner")
        self.btn_about_config_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_about_config_dir.setToolTip("Öffnet den Konfigurationsordner im Dateimanager")
        self.btn_about_config_dir.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(get_config_dir())))
        )

        links_grid.addWidget(self.btn_about_github, 0, 0)
        links_grid.addWidget(self.btn_about_releases, 0, 1)
        links_grid.addWidget(self.btn_about_issues, 1, 0)
        links_grid.addWidget(self.btn_about_config_dir, 1, 1)
        hero_vlayout.addLayout(links_grid)
        about_layout.addWidget(hero_group)

        # 2. Software-Update Group
        update_group = QGroupBox("Software-Update")
        update_layout = QVBoxLayout(update_group)
        update_layout.setContentsMargins(12, 10, 12, 10)
        update_layout.setSpacing(6)

        update_btn_row = QHBoxLayout()
        update_btn_row.setSpacing(8)
        self.btn_check_update = QPushButton("🔄 Nach Updates suchen")
        self.btn_check_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check_update.setToolTip(
            "Prüft manuell auf GitHub Releases, ob eine neuere Version vorliegt."
        )
        self.btn_check_update.clicked.connect(self._on_check_update_clicked)

        self.btn_install_update = QPushButton("⬇ Jetzt aktualisieren && neu starten")
        self.btn_install_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_install_update.setVisible(False)
        self.btn_install_update.clicked.connect(self._on_install_update_clicked)

        update_btn_row.addWidget(self.btn_check_update)
        update_btn_row.addWidget(self.btn_install_update)
        update_btn_row.addStretch(1)
        update_layout.addLayout(update_btn_row)

        self.lbl_update_status = QLabel("")
        self.lbl_update_status.setWordWrap(True)
        self.lbl_update_status.setVisible(False)
        self.lbl_update_status.setStyleSheet("color: #8E9297; font-size: 8.5pt;")
        update_layout.addWidget(self.lbl_update_status)

        about_layout.addWidget(update_group)

        # 3. Compact System & Legal Info Group (QGridLayout respects heightForWidth for wrapped labels)
        info_group = QGroupBox("System-Diagnose && Rechtliches")
        info_grid = QGridLayout(info_group)
        info_grid.setContentsMargins(12, 12, 12, 10)
        info_grid.setHorizontalSpacing(14)
        info_grid.setVerticalSpacing(6)
        info_grid.setColumnStretch(1, 1)

        is_frozen = getattr(sys, "frozen", False)
        build_mode = "Binary" if is_frozen else "Source"
        cfg_dir = get_config_dir()
        is_portable = cfg_dir.name.lower() == "local"
        storage_mode = "Portabel (local/)" if is_portable else "Systemprofil"

        lbl_sys_val = QLabel(
            f"{platform.system()} {platform.release()} ({platform.machine()}) • "
            f"Python {platform.python_version()} • Qt {qVersion()} • {build_mode}"
        )
        lbl_sys_val.setWordWrap(True)
        lbl_sys_val.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lbl_sys_val.setStyleSheet("font-size: 8.5pt;")

        lbl_cfg_val = QLabel(storage_mode)
        lbl_cfg_val.setWordWrap(True)
        lbl_cfg_val.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lbl_cfg_val.setToolTip(f"Pfad: {cfg_dir}")
        lbl_cfg_val.setStyleSheet("font-size: 8.5pt;")

        lbl_notes = QLabel(
            "Open Source (MIT) • Keine Telemetrie (externe Prüfungen optional)<br>"
            "<span style='color: #8E9297;'>Kein Produkt der FRITZ! GmbH (ehem. AVM).</span>"
        )
        lbl_notes.setWordWrap(True)
        lbl_notes.setTextFormat(Qt.TextFormat.RichText)
        lbl_notes.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        lbl_notes.setStyleSheet("font-size: 8.5pt;")

        for row_idx, (key_text, val_lbl) in enumerate(
            [
                ("Laufzeit:", lbl_sys_val),
                ("Speicherort:", lbl_cfg_val),
                ("Hinweise:", lbl_notes),
            ]
        ):
            lbl_key = QLabel(key_text)
            lbl_key.setStyleSheet("font-size: 8.5pt;")
            info_grid.addWidget(lbl_key, row_idx, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            info_grid.addWidget(val_lbl, row_idx, 1)

        about_layout.addWidget(info_group)

        about_layout.addStretch(1)
        return tab_about

    def _style_display_segment_bar(self, bar: QFrame) -> None:
        """Apply palette-aware high-contrast QSS to the segmented subpage bar (aligned with SystemBox)."""
        is_dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        if is_dark:
            track_bg = "rgba(255, 255, 255, 12)"
            track_border = "rgba(255, 255, 255, 38)"
            btn_fg = "rgba(255, 255, 255, 195)"
            hover_bg = "rgba(255, 255, 255, 20)"
            checked_bg = "palette(button)"
            checked_fg = "palette(button-text)"
        else:
            track_bg = "rgba(0, 0, 0, 12)"
            track_border = "rgba(0, 0, 0, 35)"
            btn_fg = "rgba(0, 0, 0, 195)"
            hover_bg = "rgba(0, 0, 0, 18)"
            checked_bg = "palette(base)"
            checked_fg = "palette(window-text)"

        bar.setStyleSheet(
            f"""
            QFrame#displaySegmentBar {{
                background-color: {track_bg};
                border: 1px solid {track_border};
                border-radius: 7px;
            }}
            QFrame#displaySegmentBar QPushButton {{
                background: transparent;
                color: {btn_fg};
                border: 1px solid transparent;
                border-radius: 5px;
                padding: 5px 14px;
            }}
            QFrame#displaySegmentBar QPushButton:hover:!checked {{
                background-color: {hover_bg};
                color: palette(window-text);
            }}
            QFrame#displaySegmentBar QPushButton:checked {{
                background-color: {checked_bg};
                color: {checked_fg};
                border: 1px solid palette(highlight);
                font-weight: 600;
            }}
            """
        )

    def _set_display_subpage(self, index: int) -> None:
        """Switch subpage inside the Display tab and sync segmented toggle state."""
        if index not in (0, 1):
            return
        self.display_stack.setCurrentIndex(index)
        if index == 0:
            self.btn_sub_display.setChecked(True)
        else:
            self.btn_sub_theme.setChecked(True)

    def _on_tab_changed(self, index: int) -> None:
        """Disable tab-reset button when viewing the read-only 'Über' tab."""
        self.btn_reset.setEnabled(index != self.tabs.count() - 1)

    def _apply_selected_theme(self) -> None:
        """Apply a selected color theme preset across all color buttons."""
        theme_name = self.cmb_theme.currentText()
        theme = THEMES.get(theme_name)
        if not theme:
            return
        self.btn_col_down.hex_color = theme["down"]
        self.btn_col_up.hex_color = theme["up"]
        self.btn_col_guest_down.hex_color = theme["guest_down"]
        self.btn_col_guest_up.hex_color = theme["guest_up"]
        self.btn_col_ping.hex_color = theme["ping"]
        self.btn_col_jitter.hex_color = theme["jitter"]
        self.btn_col_bg.hex_color = theme["bg"]
        self.btn_col_border.hex_color = theme["border"]
        self.btn_col_grid.hex_color = theme["grid"]
        self.btn_col_title.hex_color = theme["title"]

    def _sync_theme_dropdown_from_buttons(self) -> None:
        """Select matching theme preset in cmb_theme or 'Benutzerdefiniert'."""
        current = {
            "down": self.btn_col_down.hex_color,
            "up": self.btn_col_up.hex_color,
            "guest_down": self.btn_col_guest_down.hex_color,
            "guest_up": self.btn_col_guest_up.hex_color,
            "ping": self.btn_col_ping.hex_color,
            "jitter": self.btn_col_jitter.hex_color,
            "bg": self.btn_col_bg.hex_color,
            "border": self.btn_col_border.hex_color,
            "grid": self.btn_col_grid.hex_color,
            "title": self.btn_col_title.hex_color,
        }
        for name, preset in THEMES.items():
            if all(current[k].upper() == preset[k].upper() for k in current):
                self.cmb_theme.setCurrentText(name)
                return
        self.cmb_theme.setCurrentText("Benutzerdefiniert")

    @staticmethod
    def _wrap_in_scroll(content_widget: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content_widget)
        return scroll

    def _on_auto_link_toggled(self, checked: bool) -> None:
        self.spin_max_down.setEnabled(not checked)
        self.spin_max_up.setEnabled(not checked)

    def _on_guest_toggled(self, checked: bool) -> None:
        self.txt_user.setEnabled(checked)
        self.txt_pass.setEnabled(checked)

    def _on_local_pc_toggled(self, checked: bool) -> None:
        self.chk_pc_in_graph.setEnabled(checked)
        self.chk_pc_in_header.setEnabled(checked)

    def _on_internet_health_toggled(self, checked: bool) -> None:
        self.cmb_health_ip_mode.setEnabled(checked)
        self.spin_health_interval.setEnabled(checked)
        self.chk_health_uncached_dns.setEnabled(checked)

    def _set_network_subpage(self, idx: int) -> None:
        self.network_stack.setCurrentIndex(1 if idx == 1 else 0)

    def _update_ping_history_meta(self) -> None:
        enabled = self.chk_ping_history.isChecked()
        self.cmb_ping_history_retention.setEnabled(enabled)
        db_path = (
            self._ping_history.db_path
            if self._ping_history is not None
            else (get_config_dir() / "ping_history.db")
        )
        if self._ping_history is not None:
            has_db = self._ping_history.db_exists()
            size_bytes = self._ping_history.db_size_bytes()
        else:
            try:
                has_db = db_path.is_file()
            except OSError:
                has_db = False
            size_bytes = 0

        if has_db:
            size_str = f"{max(1, size_bytes // 1024)} KB" if size_bytes < 1024 * 1024 else f"{size_bytes / (1024 * 1024):.1f} MB".replace(".", ",")
            status_txt = f"Datei vorhanden ({size_str}): {db_path}"
        elif enabled:
            status_txt = f"Wird beim nächsten Tick angelegt: {db_path}"
        else:
            status_txt = f"Deaktiviert — Datei wird erst bei Aktivierung angelegt ({db_path})."

        self.lbl_ping_history_info.setText(
            f"{status_txt}\n"
            "Erfasst Ping, Jitter, LAN-Ping, DNS-Latenz & Störungs-Chronik (30 Tage 1-Min-Detail, danach 1-Std-Archiv)."
        )
        self.btn_open_ping_history.setEnabled(
            self._on_open_ping_history is not None and (enabled or has_db)
        )
        self.btn_delete_ping_history.setEnabled(has_db and self._ping_history is not None)

    def _on_open_ping_history_clicked(self) -> None:
        if self.chk_ping_history.isChecked() != self.config.enable_ping_history:
            self._apply_changes()
        if self._on_open_ping_history is not None:
            self._on_open_ping_history()

    def _on_delete_ping_history_clicked(self) -> None:
        if self._ping_history is None:
            return
        ans = QMessageBox.question(
            self,
            "Langzeitstatistik löschen?",
            "Möchtest du alle gespeicherten Ping- & Jitter-Langzeitdaten unwiderruflich löschen?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._ping_history.delete_database()
        self._update_ping_history_meta()

    def _on_test_connection(self) -> None:
        """Test UPnP reachability and Fritz!OS login and show immediate inline feedback."""
        host = self.txt_host.text().strip() or "fritz.box"
        port = self.spin_port.value()
        user = self.txt_user.text().strip()
        pwd = self.txt_pass.text()

        self.btn_test_conn.setEnabled(False)
        self.btn_test_conn.setText(" Teste Verbindung...")
        self.lbl_test_result.setVisible(True)
        self.lbl_test_result.setText("Verbindung wird geprüft...")
        self.lbl_test_result.setStyleSheet("color: #CCCCCC; font-size: 8pt;")
        QApplication.processEvents()

        try:
            # 1. Test basic UPnP reachability and discover box identity
            upnp_client = FritzUpnpClient(host=host, port=port, timeout=2.5)
            try:
                upnp_ok = bool(upnp_client._discover_endpoints())
            except Exception:
                upnp_ok = False

            if not upnp_ok:
                self.lbl_test_result.setText(f"✕ Fritz!Box unter '{host}:{port}' nicht erreichbar.")
                self.lbl_test_result.setStyleSheet("color: #FF5252; font-weight: bold; font-size: 8.5pt;")
                return

            # Update detected box info
            if upnp_client.box_udn:
                short_id = upnp_client.box_udn.split("-")[-1]
                box_name = upnp_client.box_name or "FRITZ!Box"
                self.lbl_bound_box.setText(f"Erkannt: {box_name} (ID: {short_id})")

            # 2. Test Fritz!OS Login if enabled (using resolved local gateway host)
            if self.chk_guest.isChecked():
                if not pwd:
                    self.lbl_test_result.setText("⚠ Bitte ein Passwort eingeben, um den Login zu testen.")
                    self.lbl_test_result.setStyleSheet("color: #FFAB00; font-weight: bold; font-size: 8.5pt;")
                    return

                client = FritzGuestMonitorClient(
                    host=upnp_client.host, username=user, password=pwd, timeout=4.0
                )
                try:
                    ok, msg, _block_time = client.test_login()
                finally:
                    client.logout(timeout=0.5)
                if ok:
                    if upnp_client.box_udn:
                        self.config.bound_box_udn = upnp_client.box_udn
                        self.config.bound_box_name = upnp_client.box_name
                        short_id = upnp_client.box_udn.split("-")[-1]
                        box_name = upnp_client.box_name or "FRITZ!Box"
                        self.lbl_bound_box.setText(f"✓ Gebunden an {box_name} (ID: {short_id})")
                        self.lbl_bound_box.setStyleSheet("color: #00E676; font-size: 8.5pt;")
                    self.lbl_test_result.setText(f"✓ {msg}")
                    self.lbl_test_result.setStyleSheet("color: #00E5FF; font-weight: bold; font-size: 8.5pt;")
                elif msg.startswith("Bitte noch"):
                    self.lbl_test_result.setText(f"⚠ {msg}")
                    self.lbl_test_result.setStyleSheet("color: #FFAB00; font-weight: bold; font-size: 8.5pt;")
                else:
                    self.lbl_test_result.setText(f"✕ {msg}")
                    self.lbl_test_result.setStyleSheet("color: #FF5252; font-weight: bold; font-size: 8.5pt;")
            else:
                self.lbl_test_result.setText("✓ UPnP erreichbar (Live-Traffic aktiv).")
                self.lbl_test_result.setStyleSheet("color: #00E5FF; font-weight: bold; font-size: 8.5pt;")
        finally:
            self.btn_test_conn.setEnabled(True)
            self.btn_test_conn.setText(" Verbindung && Login testen")

    def _load_from_config(self) -> None:
        self.txt_host.setText(self.config.fritzbox_host)
        self.spin_port.setValue(self.config.upnp_port)
        self.spin_refresh.setValue(self.config.refresh_interval_sec)
        self.spin_delay.setValue(self.config.start_delay_sec)

        self.chk_autostart.setChecked(
            is_autostart_enabled() or self.config.autostart
        )
        self.chk_always_on_top.setChecked(self.config.always_on_top)
        self.chk_locked_pos.setChecked(self.config.locked_pos)
        self.chk_snap_edges.setChecked(self.config.snap_to_edges)
        self.chk_debug_logging.setChecked(self.config.debug_logging)
        self.chk_switch_up_down.setChecked(self.config.switch_up_down)
        self.chk_show_bits.setChecked(self.config.show_as_bits)
        self.chk_compact.setChecked(self.config.compact_mode)
        self.chk_graph_only.setChecked(self.config.graph_only_mode)
        self.chk_session_totals.setChecked(self.config.show_session_totals)
        self.chk_show_peak.setChecked(self.config.show_peak_rate)
        self.chk_show_guest_meta.setChecked(self.config.show_guest_rate_labels)
        self.chk_local_fallback.setChecked(self.config.enable_local_fallback)
        self.chk_local_pc.setChecked(self.config.enable_local_traffic_monitor)
        self.chk_pc_in_graph.setChecked(self.config.show_local_traffic_in_graph)
        self.chk_pc_in_header.setChecked(self.config.show_local_traffic_in_header)
        self._on_local_pc_toggled(self.config.enable_local_traffic_monitor)
        f_idx = self.cmb_footer_mode.findData(self.config.footer_counter_mode)
        self.cmb_footer_mode.setCurrentIndex(max(0, f_idx))
        self.slider_opacity.setValue(self.config.opacity)
        self.spin_ui_scale.setValue(self.config.ui_scale_percent)

        idx = self.cmb_scale_mode.findData(self.config.scale_mode)
        self.cmb_scale_mode.setCurrentIndex(max(0, idx))
        self.chk_auto_link.setChecked(self.config.auto_link_scale)
        self.spin_max_down.setValue(self.config.manual_download_mbps)
        self.spin_max_up.setValue(self.config.manual_upload_mbps)
        self._on_auto_link_toggled(self.config.auto_link_scale)

        self.chk_ping_graph.setChecked(self.config.enable_ping_graph)
        self.cmb_ping_endpoint.setEditText(self.config.ping_endpoint)
        self.chk_ping_history.setChecked(self.config.enable_ping_history)
        ret_idx = self.cmb_ping_history_retention.findData(self.config.ping_history_retention_days)
        self.cmb_ping_history_retention.setCurrentIndex(max(0, ret_idx))
        self._update_ping_history_meta()
        self.chk_wan_pill.setChecked(self.config.show_wan_status_pill)
        self.chk_dns_pill.setChecked(self.config.enable_dns_monitor)
        self.chk_internet_health.setChecked(self.config.enable_internet_health)
        ip_idx = self.cmb_health_ip_mode.findData(self.config.health_ip_mode)
        self.cmb_health_ip_mode.setCurrentIndex(max(0, ip_idx))
        self.spin_health_interval.setValue(self.config.health_probe_interval_sec)
        self.chk_health_uncached_dns.setChecked(self.config.health_uncached_dns)
        self._on_internet_health_toggled(self.config.enable_internet_health)

        self.btn_col_down.hex_color = self.config.download_color
        self.btn_col_up.hex_color = self.config.upload_color
        self.btn_col_guest_down.hex_color = self.config.guest_download_color
        self.btn_col_guest_up.hex_color = self.config.guest_upload_color
        self.btn_col_ping.hex_color = self.config.ping_color
        self.btn_col_jitter.hex_color = self.config.jitter_color
        self.btn_col_bg.hex_color = self.config.background_color
        self.btn_col_border.hex_color = self.config.border_color
        self.btn_col_grid.hex_color = self.config.grid_color
        self.btn_col_title.hex_color = self.config.title_color
        self._sync_theme_dropdown_from_buttons()

        self.chk_guest.setChecked(self.config.enable_guest_monitor)
        self.txt_user.setText(self.config.fritz_username)
        self.txt_pass.setText(self.config.fritz_password)
        self._on_guest_toggled(self.config.enable_guest_monitor)

        if self.config.bound_box_udn:
            short_id = self.config.bound_box_udn.split("-")[-1]
            box_label = self.config.bound_box_name or "FRITZ!Box"
            self.lbl_bound_box.setText(f"✓ Gebunden an {box_label} (ID: {short_id})")
            self.lbl_bound_box.setStyleSheet("color: #00E676; font-size: 8.5pt;")
        else:
            self.lbl_bound_box.setText("Nicht gebunden (wird beim ersten Login automatisch an diesen Heim-Router gebunden)")
            self.lbl_bound_box.setStyleSheet("color: #8E9297; font-size: 8.5pt;")

    def _apply_changes(self) -> None:
        self.config.fritzbox_host = self.txt_host.text().strip() or "fritz.box"
        self.config.upnp_port = self.spin_port.value()
        self.config.refresh_interval_sec = self.spin_refresh.value()
        self.config.start_delay_sec = self.spin_delay.value()

        want_autostart = self.chk_autostart.isChecked()
        if want_autostart:
            set_autostart(True)
        elif is_autostart_enabled():
            set_autostart(False)
        self.config.autostart = want_autostart

        self.config.always_on_top = self.chk_always_on_top.isChecked()
        self.config.locked_pos = self.chk_locked_pos.isChecked()
        self.config.snap_to_edges = self.chk_snap_edges.isChecked()
        self.config.debug_logging = self.chk_debug_logging.isChecked()
        set_debug_logging(self.config.debug_logging)
        self.config.switch_up_down = self.chk_switch_up_down.isChecked()
        self.config.show_as_bits = self.chk_show_bits.isChecked()
        self.config.compact_mode = self.chk_compact.isChecked()
        self.config.graph_only_mode = self.chk_graph_only.isChecked()
        self.config.show_session_totals = self.chk_session_totals.isChecked()
        self.config.show_peak_rate = self.chk_show_peak.isChecked()
        self.config.show_guest_rate_labels = self.chk_show_guest_meta.isChecked()
        self.config.enable_local_fallback = self.chk_local_fallback.isChecked()
        self.config.enable_local_traffic_monitor = self.chk_local_pc.isChecked()
        self.config.show_local_traffic_in_graph = self.chk_pc_in_graph.isChecked()
        self.config.show_local_traffic_in_header = self.chk_pc_in_header.isChecked()
        self.config.footer_counter_mode = str(self.cmb_footer_mode.currentData() or "today")
        self.config.opacity = self.slider_opacity.value()
        self.config.ui_scale_percent = self.spin_ui_scale.value()
        self._save_geometry_to_config()

        self.config.scale_mode = str(self.cmb_scale_mode.currentData() or "sqrt")
        self.config.auto_link_scale = self.chk_auto_link.isChecked()
        self.config.manual_download_mbps = self.spin_max_down.value()
        self.config.manual_upload_mbps = self.spin_max_up.value()

        self.config.enable_ping_graph = self.chk_ping_graph.isChecked()
        self.config.ping_endpoint = self.cmb_ping_endpoint.currentText().strip() or "1.1.1.1"
        self.config.enable_ping_history = self.chk_ping_history.isChecked()
        ret_data = self.cmb_ping_history_retention.currentData()
        self.config.ping_history_retention_days = int(ret_data) if ret_data is not None else 90
        self.config.show_wan_status_pill = self.chk_wan_pill.isChecked()
        self.config.enable_dns_monitor = self.chk_dns_pill.isChecked()
        self.config.enable_internet_health = self.chk_internet_health.isChecked()
        self.config.health_ip_mode = str(self.cmb_health_ip_mode.currentData() or "auto")
        self.config.health_probe_interval_sec = self.spin_health_interval.value()
        self.config.health_uncached_dns = self.chk_health_uncached_dns.isChecked()

        self.config.download_color = self.btn_col_down.hex_color
        self.config.upload_color = self.btn_col_up.hex_color
        self.config.guest_download_color = self.btn_col_guest_down.hex_color
        self.config.guest_upload_color = self.btn_col_guest_up.hex_color
        self.config.ping_color = self.btn_col_ping.hex_color
        self.config.jitter_color = self.btn_col_jitter.hex_color
        self.config.background_color = self.btn_col_bg.hex_color
        self.config.border_color = self.btn_col_border.hex_color
        self.config.grid_color = self.btn_col_grid.hex_color
        self.config.title_color = self.btn_col_title.hex_color

        self.config.enable_guest_monitor = self.chk_guest.isChecked()
        self.config.fritz_username = self.txt_user.text().strip()
        new_pwd = self.txt_pass.text()
        pwd_changed = new_pwd != self.config.fritz_password
        self.config.fritz_password = new_pwd

        if self.config.enable_guest_monitor and new_pwd:
            if not self.config.bound_box_udn or pwd_changed:
                try:
                    probe = FritzUpnpClient(host=self.config.fritzbox_host, port=self.config.upnp_port, timeout=1.5)
                    probe._discover_endpoints()
                    if probe.box_udn:
                        self.config.bound_box_udn = probe.box_udn
                        self.config.bound_box_name = probe.box_name
                except Exception:
                    pass
        elif not new_pwd:
            self.config.bound_box_udn = ""
            self.config.bound_box_name = ""

        self.config.sanitize()
        self.config.save()
        self.on_apply()

    def _save_and_close(self) -> None:
        self._apply_changes()
        self.accept()

    def _reset_defaults(self) -> None:
        current_idx = self.tabs.currentIndex()
        tab_name = self.tabs.tabText(current_idx).replace("&&", "&")

        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("Standardwerte wiederherstellen")
        msg_box.setIcon(QMessageBox.Icon.Question)
        msg_box.setText(
            f"Möchtest du nur den aktuellen Reiter '{tab_name}' oder alle Einstellungen zurücksetzen?"
        )
        btn_tab = msg_box.addButton(f"Nur '{tab_name}' zurücksetzen", QMessageBox.ButtonRole.ActionRole)
        btn_all = msg_box.addButton("Alle Einstellungen zurücksetzen", QMessageBox.ButtonRole.DestructiveRole)
        btn_cancel = msg_box.addButton("Abbrechen", QMessageBox.ButtonRole.RejectRole)
        msg_box.setDefaultButton(btn_tab)

        msg_box.exec()
        clicked = msg_box.clickedButton()

        if clicked == btn_tab:
            self._reset_single_tab(current_idx)
        elif clicked == btn_all:
            self.config.reset_defaults()
            self._load_from_config()
            self.config.save()
            self.on_apply()

    def _reset_single_tab(self, tab_idx: int) -> None:
        """Reset only the settings belonging to a specific tab index."""
        defaults = AppConfig()

        if tab_idx == 0:  # Allgemein
            self.chk_autostart.setChecked(defaults.autostart)
            self.spin_delay.setValue(defaults.start_delay_sec)
            self.chk_always_on_top.setChecked(defaults.always_on_top)
            self.chk_locked_pos.setChecked(defaults.locked_pos)
            self.chk_snap_edges.setChecked(defaults.snap_to_edges)
            self.slider_opacity.setValue(defaults.opacity)
        elif tab_idx == 1:  # FRITZ!Box
            self.txt_host.setText(defaults.fritzbox_host)
            self.spin_port.setValue(defaults.upnp_port)
            self.spin_refresh.setValue(defaults.refresh_interval_sec)
            self.chk_guest.setChecked(defaults.enable_guest_monitor)
            self.txt_user.setText(defaults.fritz_username)
            self.txt_pass.setText(defaults.fritz_password)
            self.lbl_bound_box.setText("Nicht gebunden (wird beim ersten Login automatisch an diesen Heim-Router gebunden)")
            self.lbl_bound_box.setStyleSheet("color: #8E9297; font-size: 8.5pt;")
            self.lbl_test_result.setVisible(False)
        elif tab_idx == 2:  # Anzeige (Darstellung & Layout + Themes & Farben)
            self.spin_ui_scale.setValue(defaults.ui_scale_percent)
            self.slider_opacity.setValue(defaults.opacity)
            idx = self.cmb_scale_mode.findData(defaults.scale_mode)
            self.cmb_scale_mode.setCurrentIndex(max(0, idx))
            self.chk_auto_link.setChecked(defaults.auto_link_scale)
            self.spin_max_down.setValue(defaults.manual_download_mbps)
            self.spin_max_up.setValue(defaults.manual_upload_mbps)
            self.chk_compact.setChecked(defaults.compact_mode)
            self.chk_graph_only.setChecked(defaults.graph_only_mode)
            self.chk_switch_up_down.setChecked(defaults.switch_up_down)
            self.chk_show_bits.setChecked(defaults.show_as_bits)
            self.chk_show_peak.setChecked(defaults.show_peak_rate)
            self.chk_show_guest_meta.setChecked(defaults.show_guest_rate_labels)
            self.chk_session_totals.setChecked(defaults.show_session_totals)
            f_idx = self.cmb_footer_mode.findData(defaults.footer_counter_mode)
            self.cmb_footer_mode.setCurrentIndex(max(0, f_idx))
            self.btn_col_down.hex_color = defaults.download_color
            self.btn_col_up.hex_color = defaults.upload_color
            self.btn_col_guest_down.hex_color = defaults.guest_download_color
            self.btn_col_guest_up.hex_color = defaults.guest_upload_color
            self.btn_col_ping.hex_color = defaults.ping_color
            self.btn_col_jitter.hex_color = defaults.jitter_color
            self.btn_col_bg.hex_color = defaults.background_color
            self.btn_col_border.hex_color = defaults.border_color
            self.btn_col_grid.hex_color = defaults.grid_color
            self.btn_col_title.hex_color = defaults.title_color
            self._sync_theme_dropdown_from_buttons()
        elif tab_idx == 3:  # Netzwerk
            self.chk_local_fallback.setChecked(defaults.enable_local_fallback)
            self.chk_local_pc.setChecked(defaults.enable_local_traffic_monitor)
            self.chk_pc_in_graph.setChecked(defaults.show_local_traffic_in_graph)
            self.chk_pc_in_header.setChecked(defaults.show_local_traffic_in_header)
            self.chk_ping_graph.setChecked(defaults.enable_ping_graph)
            self.cmb_ping_endpoint.setEditText(defaults.ping_endpoint)
            self.chk_ping_history.setChecked(defaults.enable_ping_history)
            ret_idx = self.cmb_ping_history_retention.findData(defaults.ping_history_retention_days)
            self.cmb_ping_history_retention.setCurrentIndex(max(0, ret_idx))
            self._update_ping_history_meta()
            self.chk_wan_pill.setChecked(defaults.show_wan_status_pill)
            self.chk_dns_pill.setChecked(defaults.enable_dns_monitor)
            self.chk_internet_health.setChecked(defaults.enable_internet_health)
            ip_idx = self.cmb_health_ip_mode.findData(defaults.health_ip_mode)
            self.cmb_health_ip_mode.setCurrentIndex(max(0, ip_idx))
            self.spin_health_interval.setValue(defaults.health_probe_interval_sec)
            self.chk_health_uncached_dns.setChecked(defaults.health_uncached_dns)
            self._on_internet_health_toggled(defaults.enable_internet_health)

    def _copy_diagnostics_to_clipboard(self) -> None:
        """Copy an anonymized system & log diagnostics report to the clipboard."""
        report = collect_diagnostics_report(self.config, qt_version=qVersion())
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(report)
        QMessageBox.information(
            self,
            "Diagnose-Bericht kopiert",
            "Der anonymisierte Diagnose-Bericht wurde in die Zwischenablage kopiert.\n"
            "Passwörter, Benutzernamen und private IP-Adressen wurden automatisch entfernt.",
        )

    def _on_report_bug_clicked(self) -> None:
        """Ask the user whether to include anonymized diagnostics before opening GitHub Issues."""
        report = collect_diagnostics_report(self.config, qt_version=qVersion())

        dlg = QDialog(self)
        dlg.setWindowTitle("Fehler auf GitHub melden")
        dlg.resize(560, 400)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        lbl_intro = QLabel(
            "Möchtest du die folgenden anonymisierten System- und Log-Daten an deinen "
            "GitHub-Fehlerbericht anhängen?\n"
            "Es findet kein automatischer Upload statt — du kannst den Bericht auf GitHub "
            "vor dem Absenden prüfen und bearbeiten."
        )
        lbl_intro.setWordWrap(True)
        layout.addWidget(lbl_intro)

        preview = QPlainTextEdit()
        preview.setReadOnly(True)
        preview.setPlainText(report)
        preview.setStyleSheet("font-family: Consolas, monospace; font-size: 8.5pt;")
        layout.addWidget(preview, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_with_diag = QPushButton("Mit Diagnose-Daten auf GitHub melden")
        btn_with_diag.setDefault(True)
        btn_without_diag = QPushButton("Ohne Diagnose-Daten öffnen")
        btn_cancel = QPushButton("Abbrechen")

        choice = {"mode": "cancel"}

        def _accept_with_diag() -> None:
            choice["mode"] = "with_diag"
            dlg.accept()

        def _accept_without_diag() -> None:
            choice["mode"] = "without_diag"
            dlg.accept()

        btn_with_diag.clicked.connect(_accept_with_diag)
        btn_without_diag.clicked.connect(_accept_without_diag)
        btn_cancel.clicked.connect(dlg.reject)

        btn_row.addStretch(1)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_without_diag)
        btn_row.addWidget(btn_with_diag)
        layout.addLayout(btn_row)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        if choice["mode"] == "without_diag":
            QDesktopServices.openUrl(QUrl(self.GITHUB_ISSUES_URL))
            return

        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(report)

        issue_url, truncated = build_github_issue_url(report, self.GITHUB_ISSUES_URL)
        QDesktopServices.openUrl(QUrl(issue_url))
        if truncated:
            QMessageBox.information(
                self,
                "Diagnose-Bericht in Zwischenablage",
                "Da der Log-Ausschnitt sehr lang war, wurde der vollständige Diagnose-Bericht "
                "zusätzlich in die Zwischenablage kopiert (auf GitHub mit Strg+V einfügbar).",
            )

    def _cleanup_update_thread(self) -> None:
        """Stop and detach any running background update thread cleanly."""
        if self._update_thread is not None:
            if self._update_thread.isRunning():
                self._update_thread.quit()
                self._update_thread.wait(1500)
            self._update_thread = None
            self._update_worker = None

    def _on_check_update_clicked(self) -> None:
        """Start a non-blocking GitHub Release check on the 'Über' tab."""
        if self._update_thread is not None and self._update_thread.isRunning():
            return

        self.btn_check_update.setEnabled(False)
        self.btn_install_update.setVisible(False)
        self.lbl_update_status.setVisible(True)
        self.lbl_update_status.setText("Suche auf GitHub nach neuer Version...")
        self.lbl_update_status.setStyleSheet("color: #CCCCCC; font-size: 8.5pt;")

        thread = QThread(self)
        worker = _UpdateCheckWorker()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_check_update_finished)
        worker.failed.connect(self._on_check_update_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._on_update_thread_finished)
        self._update_thread = thread
        self._update_worker = worker
        thread.start()

    def _on_update_thread_finished(self) -> None:
        self._update_thread = None
        self._update_worker = None

    def _on_check_update_finished(self, info: UpdateInfo) -> None:
        self.btn_check_update.setEnabled(True)
        self.lbl_update_status.setVisible(True)
        self._latest_update_info = info

        if not info.is_update_available:
            self.btn_install_update.setVisible(False)
            self.lbl_update_status.setText(
                f"✓ TrafficBox v{info.current_version} ist auf dem neuesten Stand."
            )
            self.lbl_update_status.setStyleSheet("color: #00E676; font-size: 8.5pt;")
            return

        can_update, reason = can_self_update()
        if can_update and info.asset_url and info.checksums_url:
            self.lbl_update_status.setText(
                f"Neue Version v{info.latest_version} verfügbar!"
            )
            self.lbl_update_status.setStyleSheet("color: #00E5FF; font-weight: bold; font-size: 8.5pt;")
            self.btn_install_update.setVisible(True)
            self.btn_install_update.setEnabled(True)
        else:
            self.btn_install_update.setVisible(False)
            detail = reason or f"Kein passendes Release-Paket ({info.asset_name}) gefunden."
            self.lbl_update_status.setText(
                f"Neue Version v{info.latest_version} verfügbar — {detail} "
                "Nutze oben 'Releases' für den manuellen Download."
            )
            self.lbl_update_status.setStyleSheet("color: #FFAB00; font-size: 8.5pt;")

    def _on_check_update_failed(self, error_msg: str) -> None:
        self.btn_check_update.setEnabled(True)
        self.btn_install_update.setVisible(False)
        self.lbl_update_status.setVisible(True)
        self.lbl_update_status.setText(f"✕ {error_msg}")
        self.lbl_update_status.setStyleSheet("color: #FF5252; font-size: 8.5pt;")

    def _on_install_update_clicked(self) -> None:
        """Confirm and run SHA256-verified download + self-update + restart."""
        info = self._latest_update_info
        if info is None or not info.is_update_available:
            return
        if self._update_thread is not None and self._update_thread.isRunning():
            return

        confirm_box = QMessageBox(self)
        confirm_box.setIcon(QMessageBox.Icon.Question)
        confirm_box.setWindowTitle("Update installieren")
        confirm_box.setText(
            f"TrafficBox v{info.latest_version} jetzt herunterladen und das Widget automatisch neu starten?"
        )
        btn_yes = confirm_box.addButton("Ja, aktualisieren", QMessageBox.ButtonRole.YesRole)
        confirm_box.addButton("Abbrechen", QMessageBox.ButtonRole.NoRole)
        confirm_box.setDefaultButton(btn_yes)
        confirm_box.exec()
        if confirm_box.clickedButton() is not btn_yes:
            return

        self.btn_check_update.setEnabled(False)
        self.btn_install_update.setEnabled(False)
        self.lbl_update_status.setVisible(True)
        self.lbl_update_status.setText("Lade Prüfsummen herunter...")
        self.lbl_update_status.setStyleSheet("color: #00E5FF; font-size: 8.5pt;")

        thread = QThread(self)
        worker = _UpdateApplyWorker(info)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_update_progress)
        worker.finished.connect(self._on_install_update_finished)
        worker.failed.connect(self._on_install_update_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._on_update_thread_finished)
        self._update_thread = thread
        self._update_worker = worker
        thread.start()

    def _on_update_progress(self, stage: str, done: int, total: int) -> None:
        if stage == "checksums":
            self.lbl_update_status.setText("Lade SHA256-Prüfsummen...")
        elif stage == "download":
            if total > 0:
                pct = min(100, int(done * 100 / total))
                mb_done = done / (1024 * 1024)
                mb_total = total / (1024 * 1024)
                self.lbl_update_status.setText(
                    f"Lade Update herunter: {pct}% ({mb_done:.1f} / {mb_total:.1f} MB)..."
                )
            else:
                mb_done = done / (1024 * 1024)
                self.lbl_update_status.setText(f"Lade Update herunter ({mb_done:.1f} MB)...")
        elif stage == "verify":
            self.lbl_update_status.setText("Prüfe SHA256-Signatur...")
        elif stage == "apply":
            self.lbl_update_status.setText("Installiere Update und starte neu...")

    def _on_install_update_finished(self) -> None:
        self.lbl_update_status.setVisible(True)
        self.lbl_update_status.setText("✓ Update bereit — TrafficBox startet neu...")
        self.lbl_update_status.setStyleSheet("color: #00E676; font-weight: bold; font-size: 8.5pt;")
        self._save_geometry_to_config()
        self.config.save()
        self.hide()
        quit_cb = self._on_request_quit or QApplication.quit
        QTimer.singleShot(150, quit_cb)

    def _on_install_update_failed(self, error_msg: str) -> None:
        self.btn_check_update.setEnabled(True)
        self.btn_install_update.setEnabled(True)
        self.lbl_update_status.setVisible(True)
        self.lbl_update_status.setText(f"✕ {error_msg}")
        self.lbl_update_status.setStyleSheet("color: #FF5252; font-size: 8.5pt;")
        QMessageBox.warning(self, "Update fehlgeschlagen", error_msg)
