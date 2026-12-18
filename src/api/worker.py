"""Background worker orchestrating network polling for UPnP, Fritz!OS, ping, and local traffic."""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import QObject, Signal, Slot

from src.api.fritz_monitor import FritzGuestMonitorClient
from src.api.internet_health import InternetHealthMonitor
from src.api.local_traffic import LocalTrafficMonitor
from src.api.models import OnlineCounterStats, TrafficSample
from src.api.net_health import NetworkHealthMonitor, set_shutting_down
from src.api.network_context import (
    NETWORK_MODE_LOCAL,
    classify_network_mode,
    has_active_vpn_interface,
    is_metered_connection,
)
from src.api.ping_history import PingHistoryStore
from src.api.upnp_client import FritzUpnpClient
from src.config import AppConfig, get_config_dir

logger = logging.getLogger("trafficbox.worker")


class PollingWorker(QObject):
    """Background worker that polls Fritz!Box UPnP & optional Guest Monitor off the GUI thread."""

    sample_ready = Signal(object)
    poll_finished = Signal()

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self.config = config
        self.upnp = FritzUpnpClient(
            host=self.config.fritzbox_host,
            port=self.config.upnp_port,
        )
        self.guest_client = FritzGuestMonitorClient(
            host=self.upnp.host,
            username=self.config.fritz_username,
            password=self.config.fritz_password,
        )
        self.net_health = NetworkHealthMonitor(endpoint=self.config.ping_endpoint)
        self.internet_health = InternetHealthMonitor(
            probe_interval_sec=self.config.health_probe_interval_sec,
            ip_mode=self.config.health_ip_mode,
            enable_uncached_dns=self.config.health_uncached_dns,
            enable_dns_monitor=self.config.enable_dns_monitor,
        )
        self.local_traffic = LocalTrafficMonitor()
        self.ping_history = PingHistoryStore(
            db_path=get_config_dir() / "ping_history.db",
            enabled=self.config.enable_ping_history,
            retention_days=self.config.ping_history_retention_days,
        )
        self._cached_counters = OnlineCounterStats()
        self._counter_tick: int = 0
        self._last_upnp_probe_ts: float = 0.0
        self._last_poll_completed_ts: float = -999.0
        self._last_home_box_ok_ts: float = -9999.0
        self._last_box_error: str = ""
        self._box_unreachable: bool = False
        self._vpn_active: bool = False
        self._last_vpn_check_ts: float = -999.0
        self._metered_active: bool = False
        self._last_metered_check_ts: float = -999.0
        self._last_metered_mode: str = ""
        self._last_counter_attempt_ts: float = -999.0
        self._busy = False
        self._stopped = False

    UPNP_RETRY_COOLDOWN_SEC: float = 10.0
    VPN_CHECK_INTERVAL_SEC: float = 10.0
    METERED_CHECK_INTERVAL_SEC: float = 30.0
    MIN_POLL_GAP_SEC: float = 0.25
    HOME_BOX_OUTAGE_GRACE_SEC: float = 300.0
    SLOW_POLL_WARN_SEC: float = 1.5
    COUNTER_RETRY_COOLDOWN_SEC: float = 30.0

    def _is_vpn_active(self, now_mono: float) -> bool:
        if (now_mono - self._last_vpn_check_ts) >= self.VPN_CHECK_INTERVAL_SEC:
            self._vpn_active = has_active_vpn_interface()
            self._last_vpn_check_ts = now_mono
        return self._vpn_active

    def _is_metered_connection(self, now_mono: float, network_mode: str) -> bool:
        """Check OS metered/hotspot flag at most once every 30s or on network-mode switch."""
        if network_mode == NETWORK_MODE_LOCAL:
            self._metered_active = False
            self._last_metered_mode = network_mode
            return False
        mode_changed = network_mode != self._last_metered_mode
        if mode_changed or (now_mono - self._last_metered_check_ts) >= self.METERED_CHECK_INTERVAL_SEC:
            self._metered_active = is_metered_connection()
            self._last_metered_check_ts = now_mono
            self._last_metered_mode = network_mode
        return self._metered_active

    def stop(self) -> None:
        """Immediately mark worker as stopped to abort pending/future polls during OS shutdown."""
        self._stopped = True
        set_shutting_down(True)
        self.internet_health.stop()
        self.ping_history.flush(min_samples=5)
        self.ping_history.close()
        try:
            self.guest_client.logout(timeout=0.4)
        except Exception:
            pass

    @Slot()
    def poll_once(self) -> None:
        """Execute a single network poll and emit the resulting TrafficSample."""
        if self._busy or self._stopped:
            return
        now = time.monotonic()
        if (now - self._last_poll_completed_ts) < self.MIN_POLL_GAP_SEC:
            self.poll_finished.emit()
            return
        self._busy = True
        dur_upnp = 0.0
        dur_guest = 0.0
        dur_counters = 0.0
        dur_ping = 0.0
        dur_local = 0.0
        dur_metered = 0.0
        try:
            if (
                self._box_unreachable
                and (now - self._last_upnp_probe_ts) < self.UPNP_RETRY_COOLDOWN_SEC
            ):
                sample = TrafficSample(
                    box_reachable=False,
                    physical_link_up=False,
                    wan_connected=False,
                    is_connected=False,
                    connection_status="Nicht erreichbar",
                    error_message=self._last_box_error,
                )
            else:
                self.upnp.update_target(self.config.fritzbox_host, self.config.upnp_port)
                self.guest_client.update_credentials(
                    self.upnp.host, self.config.fritz_username, self.config.fritz_password
                )
                self._last_upnp_probe_ts = now
                prev_unreachable = self._box_unreachable
                t0 = time.monotonic()
                sample = self.upnp.fetch_sample()
                dur_upnp = time.monotonic() - t0
                self._box_unreachable = not sample.box_reachable
                if self._box_unreachable != prev_unreachable:
                    if self._box_unreachable:
                        logger.warning(
                            "FRITZ!Box unreachable (%s)",
                            sample.error_message or sample.connection_status,
                        )
                    else:
                        logger.info(
                            "FRITZ!Box reachable again (status=%s)",
                            sample.connection_status,
                        )
            if self._stopped:
                return

            # Guard against foreign Fritz!Box login attempts (roaming / multi-box protection, fail-closed)
            is_foreign = False
            if sample.box_reachable:
                if self.config.bound_box_udn:
                    if not sample.box_udn or sample.box_udn.lower() != self.config.bound_box_udn.lower():
                        is_foreign = True
                elif sample.box_udn and self.config.fritz_password:
                    # Auto-bind initial box if credentials exist but bound_box_udn was not yet stored
                    self.config.bound_box_udn = sample.box_udn
                    self.config.bound_box_name = sample.box_name
                    self.config.save()

            sample.is_foreign_box = is_foreign
            has_verified_box = (not self.config.bound_box_udn) or bool(sample.box_udn)

            if (
                sample.box_reachable
                and sample.is_connected
                and self.config.enable_guest_monitor
                and self.config.fritz_password
                and not is_foreign
                and has_verified_box
                and not self._stopped
            ):
                self.guest_client.update_credentials(
                    self.upnp.host,
                    self.config.fritz_username,
                    self.config.fritz_password,
                )
                t0 = time.monotonic()
                g_down, g_up, g_ok = self.guest_client.fetch_guest_rates_bps()
                dur_guest = time.monotonic() - t0
                if g_ok:
                    sample.guest_download_bps = min(sample.download_bps, g_down)
                    sample.guest_upload_bps = min(sample.upload_bps, g_up)
                    sample.guest_active = True

                need_counters = (
                    self._counter_tick % 15 == 0
                    or (
                        not self._cached_counters.is_available
                        and (now - self._last_counter_attempt_ts) >= self.COUNTER_RETRY_COOLDOWN_SEC
                    )
                )
                if need_counters and not self._stopped:
                    self._last_counter_attempt_ts = now
                    t0 = time.monotonic()
                    fresh_counters = self.guest_client.fetch_online_counters()
                    dur_counters = time.monotonic() - t0
                    if fresh_counters.is_available:
                        self._cached_counters = fresh_counters
                    else:
                        self._cached_counters = OnlineCounterStats()
                self._counter_tick += 1
                sample.online_counters = self._cached_counters
            else:
                self._counter_tick = 0
                self._cached_counters = OnlineCounterStats()

            if self._stopped:
                return

            # Execute network health diagnostics off the GUI thread
            self.net_health.set_endpoint(self.config.ping_endpoint)
            use_uncached_dns = (
                self.config.enable_internet_health
                and self.config.health_uncached_dns
            )
            t0 = time.monotonic()
            ping_val, jitter_val, dns_ip, dns_ms = self.net_health.tick(
                check_ping=self.config.enable_ping_graph,
                check_dns=self.config.enable_dns_monitor and not use_uncached_dns,
            )
            dur_ping = time.monotonic() - t0
            sample.ping_ms = ping_val
            sample.jitter_ms = jitter_val
            sample.ping_lost = bool(self.config.enable_ping_graph and ping_val is None)
            sample.active_dns_ip = dns_ip
            sample.dns_ms = dns_ms

            if self._stopped:
                return

            # Fallback to local network adapter traffic when no Fritz!Box is reachable
            if (
                not sample.box_reachable
                and self.config.enable_local_fallback
                and not self._stopped
            ):
                t0 = time.monotonic()
                pc_down, pc_up, pc_ok = self.local_traffic.fetch_rates_bps()
                dur_local = time.monotonic() - t0
                if pc_ok:
                    sample.is_local_fallback = True
                    sample.is_connected = True
                    sample.download_bps = pc_down
                    sample.upload_bps = pc_up
                    sample.session_bytes_received = self.local_traffic.session_bytes_received
                    sample.session_bytes_sent = self.local_traffic.session_bytes_sent
                    sample.connection_status = "Lokal (Fallback)"
            # Measure local device (PC) traffic overlay if Fritz!Box is connected and option is enabled
            elif (
                sample.box_reachable
                and sample.is_connected
                and self.config.enable_local_traffic_monitor
            ):
                t0 = time.monotonic()
                pc_down, pc_up, pc_ok = self.local_traffic.fetch_rates_bps()
                dur_local = time.monotonic() - t0
                if pc_ok:
                    sample.local_pc_active = True
                    # Detect LAN/NAS spikes (where local traffic significantly exceeds Fritz!Box WAN throughput)
                    is_down_lan = pc_down > (sample.download_bps * 1.5) and pc_down > (5 * 1024 * 1024)
                    is_up_lan = pc_up > (sample.upload_bps * 1.5) and pc_up > (5 * 1024 * 1024)
                    sample.local_pc_is_lan_spike = is_down_lan or is_up_lan

                    # Clamp internet share so it never exceeds WAN bandwidth in the graph
                    sample.local_pc_download_bps = min(sample.download_bps, pc_down)
                    sample.local_pc_upload_bps = min(sample.upload_bps, pc_up)

            line_util = self._compute_line_utilization(sample)
            vpn_active = self._is_vpn_active(now)
            if sample.box_reachable and not is_foreign and not vpn_active:
                self._last_home_box_ok_ts = now
                self._last_box_error = ""
            elif not sample.box_reachable and sample.error_message:
                self._last_box_error = sample.error_message

            recent_home_outage = (
                not vpn_active
                and self._last_home_box_ok_ts > -9000.0
                and (now - self._last_home_box_ok_ts) <= self.HOME_BOX_OUTAGE_GRACE_SEC
            )
            sample.network_mode = classify_network_mode(
                box_reachable=sample.box_reachable,
                is_local_fallback=sample.is_local_fallback,
                vpn_active=vpn_active,
                is_foreign_box=sample.is_foreign_box,
                recent_home_box_outage=recent_home_outage,
            )
            t0 = time.monotonic()
            sample.is_metered = self._is_metered_connection(now, sample.network_mode)
            dur_metered = time.monotonic() - t0

            self.ping_history.configure(
                enabled=self.config.enable_ping_history,
                retention_days=self.config.ping_history_retention_days,
            )

            if self.config.enable_internet_health and not self._stopped:
                self.internet_health.configure(
                    probe_interval_sec=self.config.health_probe_interval_sec,
                    ip_mode=self.config.health_ip_mode,
                    enable_uncached_dns=self.config.health_uncached_dns,
                    enable_dns_monitor=self.config.enable_dns_monitor,
                )
                router_host = self.upnp.host if sample.box_reachable else ""
                snapshot = self.internet_health.record_tick(
                    ping_val,
                    box_reachable=sample.box_reachable,
                    physical_link_up=sample.physical_link_up,
                    wan_connected=sample.wan_connected,
                    is_local_fallback=sample.is_local_fallback,
                    router_host=router_host,
                    router_error=self._last_box_error,
                    line_utilization=line_util,
                    ping_enabled=self.config.enable_ping_graph,
                    network_mode=sample.network_mode,
                )
                sample.health = snapshot
                if self.config.health_uncached_dns and self.config.enable_dns_monitor:
                    if snapshot.dns_ip:
                        sample.active_dns_ip = snapshot.dns_ip
                    sample.dns_ms = snapshot.dns_ms if snapshot.dns_ok else None

            if (
                self.config.enable_ping_graph
                and self.config.enable_ping_history
                and not self._stopped
            ):
                self.ping_history.record_sample(
                    ping_val,
                    jitter_val,
                    ping_lost=sample.ping_lost,
                    line_utilization=line_util,
                    endpoint=self.config.ping_endpoint,
                    lan_ping_ms=sample.health.lan_ping_ms,
                    dns_ms=sample.dns_ms,
                    dns_ok=sample.health.dns_ok,
                    network_mode=sample.network_mode,
                )
            if (
                self.config.enable_internet_health
                and self.config.enable_ping_history
                and not self._stopped
            ):
                h = sample.health
                self.ping_history.record_health_status(
                    h.status.value,
                    short_tag=h.short_tag,
                    reason=h.reason,
                    lan_ok=h.lan_ok,
                    ipv4_ok=h.ipv4_ok,
                    ipv6_ok=h.ipv6_ok,
                    dns_ok=h.dns_ok,
                    network_mode=sample.network_mode,
                )

            if not self._stopped:
                self.sample_ready.emit(sample)
        except Exception:
            logger.exception("Unexpected error during polling cycle")
        finally:
            end_mono = time.monotonic()
            total_dur = end_mono - now
            if total_dur >= self.SLOW_POLL_WARN_SEC:
                logger.warning(
                    "Slow poll cycle: %.2fs (upnp=%.2fs, guest=%.2fs, counters=%.2fs, ping=%.2fs, local=%.2fs, metered=%.2fs)",
                    total_dur,
                    dur_upnp,
                    dur_guest,
                    dur_counters,
                    dur_ping,
                    dur_local,
                    dur_metered,
                )
            self._last_poll_completed_ts = end_mono
            self._busy = False
            self.poll_finished.emit()

    def _compute_line_utilization(self, sample: TrafficSample) -> float:
        """Compute current WAN utilization ratio in [0.0, 1.0] for baseline bufferbloat guard."""
        if not sample.is_connected:
            return 0.0
        if self.config.auto_link_scale and sample.max_download_bps > 0:
            max_down = sample.max_download_bps
        else:
            max_down = max(1024.0, (self.config.manual_download_mbps * 1_000_000.0) / 8.0)

        if self.config.auto_link_scale and sample.max_upload_bps > 0:
            max_up = sample.max_upload_bps
        else:
            max_up = max(1024.0, (self.config.manual_upload_mbps * 1_000_000.0) / 8.0)

        down_u = sample.download_bps / max_down if max_down > 0 else 0.0
        up_u = sample.upload_bps / max_up if max_up > 0 else 0.0
        return max(0.0, min(1.0, max(down_u, up_u)))

    @Slot()
    def trigger_health_probe(self) -> None:
        """Trigger an immediate on-demand internet health check in the background."""
        if not self._stopped and self.config.enable_internet_health:
            self.internet_health.trigger_probe_now()

    @Slot()
    def reset_session(self) -> None:
        """Reset cumulative session counters."""
        self.upnp.reset_session_counters()
        self.local_traffic.reset_session_counters()

    @Slot()
    def reload_credentials(self) -> None:
        """Reset cached session and counters when user updates settings."""
        self._cached_counters = OnlineCounterStats()
        self._counter_tick = 0
        self._last_upnp_probe_ts = 0.0
        self._last_home_box_ok_ts = -9999.0
        self._last_box_error = ""
        self._box_unreachable = False
        self._last_counter_attempt_ts = -999.0
        self.upnp.update_target(self.config.fritzbox_host, self.config.upnp_port)
        self.guest_client.update_credentials(
            self.upnp.host,
            self.config.fritz_username,
            self.config.fritz_password,
        )
        self.internet_health.configure(
            probe_interval_sec=self.config.health_probe_interval_sec,
            ip_mode=self.config.health_ip_mode,
            enable_uncached_dns=self.config.health_uncached_dns,
            enable_dns_monitor=self.config.enable_dns_monitor,
        )
