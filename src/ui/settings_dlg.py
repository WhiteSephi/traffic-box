"""Settings dialog for configuring the TrafficBox Widget."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QObject, QPoint, QRect, QSize, Qt, QThread, QTimer
from PySide6.QtGui import QCloseEvent, QHideEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.api.ping_history import PingHistoryStore
from src.api.upnp_client import FritzUpnpClient
from src.autostart import is_autostart_enabled, set_autostart
from src.config import AppConfig
from src.logger import set_debug_logging
from src.ui.color_picker import ColorButton, ModernColorPickerPopup, THEMES  # noqa: F401
from src.ui.settings.tab_about import SettingsAboutMixin
from src.ui.settings.tabs_display_network import SettingsDisplayNetworkMixin
from src.ui.settings.tabs_general_fritz import SettingsGeneralFritzMixin
from src.ui.tray import create_router_icon
from src.updater import UpdateInfo


class SettingsDialog(
    SettingsGeneralFritzMixin,
    SettingsDisplayNetworkMixin,
    SettingsAboutMixin,
    QDialog,
):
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
        self._pending_restore_pos: QPoint | None = None
        self._geometry_saved_on_close: bool = False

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

        if self.config.settings_pos_x != -1 or self.config.settings_pos_y != -1:
            target_pt = QPoint(self.config.settings_pos_x, self.config.settings_pos_y)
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
        if self._pending_restore_pos is not None:
            pos = self._pending_restore_pos
            self._pending_restore_pos = None
            app = QApplication.instance()
            if app is None or app.platformName() != "wayland":
                QTimer.singleShot(50, lambda p=pos: self.move(p) if self.isVisible() else None)

    def _save_geometry_to_config(self) -> None:
        """Store current window geometry in config."""
        app = QApplication.instance()
        if app is None or app.platformName() != "wayland":
            self.config.settings_pos_x = self.x()
            self.config.settings_pos_y = self.y()
        if self.width() > 0 and self.height() > 0:
            self.config.settings_width = self.width()
            self.config.settings_height = self.height()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._cleanup_update_thread()
        self._save_geometry_to_config()
        self._geometry_saved_on_close = True
        self.config.save()
        super().closeEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        if not self._geometry_saved_on_close:
            self._save_geometry_to_config()
        super().hideEvent(event)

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

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)

        self.tabs = QTabWidget(self)
        root_layout.addWidget(self.tabs)

        self.tabs.addTab(self._wrap_in_scroll(self._build_general_tab()), "Allgemein")
        self.tabs.addTab(self._wrap_in_scroll(self._build_fritz_tab()), "FRITZ!Box")
        self.tabs.addTab(self._build_display_tab(), "Anzeige")
        self.tabs.addTab(self._build_network_tab(), "Netzwerk")
        self.tabs.addTab(self._wrap_in_scroll(self._build_about_tab()), "Über")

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

    def _on_tab_changed(self, index: int) -> None:
        """Disable tab-reset button when viewing the read-only 'Über' tab."""
        self.btn_reset.setEnabled(index != self.tabs.count() - 1)

    @staticmethod
    def _wrap_in_scroll(content_widget: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content_widget)
        return scroll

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
        self.chk_show_tooltip.setChecked(self.config.show_connection_tooltip)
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
        self.spin_history_sec.setValue(self.config.history_seconds)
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
        self.config.show_connection_tooltip = self.chk_show_tooltip.isChecked()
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
        self.config.history_seconds = self.spin_history_sec.value()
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
        msg_box.addButton("Abbrechen", QMessageBox.ButtonRole.RejectRole)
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
            self.spin_refresh.setValue(defaults.refresh_interval_sec)
            self.chk_show_tooltip.setChecked(defaults.show_connection_tooltip)
        elif tab_idx == 1:  # FRITZ!Box
            self.txt_host.setText(defaults.fritzbox_host)
            self.spin_port.setValue(defaults.upnp_port)
            self.chk_local_fallback.setChecked(defaults.enable_local_fallback)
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
            self.spin_history_sec.setValue(defaults.history_seconds)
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
