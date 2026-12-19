"""Configuration management and environment variable loader."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from src.api.crypto import decrypt_secret, encrypt_secret

_HOSTNAME_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$"
)
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def is_valid_host(value: object) -> bool:
    """Return True if value is a safe IPv4 address or hostname without URL/CLI control chars."""
    if not isinstance(value, str):
        return False
    s = value.strip()
    if not s or len(s) > 253 or s.startswith("-"):
        return False
    if any(ord(ch) < 32 or ch.isspace() or ch in "@/\\?#:;'\"" for ch in s):
        return False
    try:
        ipaddress.IPv4Address(s)
        return True
    except ipaddress.AddressValueError:
        pass
    if all(part.isdigit() for part in s.rstrip(".").split(".")):
        return False
    return bool(_HOSTNAME_RE.match(s))


def _log_warn(msg: str) -> None:
    """Safely log a warning even when running as a windowless GUI binary (sys.stderr is None)."""
    if sys.stderr is not None:
        try:
            print(msg, file=sys.stderr)
        except OSError:
            pass


def read_dotenv_file(env_path: Path | None = None) -> dict[str, str]:
    """Read key-value pairs from a local .env file without mutating os.environ."""
    target = env_path or Path.cwd() / ".env"
    parsed: dict[str, str] = {}
    if not target.is_file():
        return parsed
    try:
        for raw_line in target.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip("'").strip('"')
            if key and key not in parsed:
                parsed[key] = value
    except OSError as exc:
        _log_warn(f"[WARN] Konnte .env nicht lesen: {exc}")
    return parsed


def load_dotenv_file(env_path: Path | None = None) -> None:
    """Load key-value pairs from a local .env file without external dependencies."""
    for key, value in read_dotenv_file(env_path).items():
        if key not in os.environ:
            os.environ[key] = value


def get_app_dir() -> Path:
    """Return the application root directory (EXE folder when frozen, project root otherwise)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_config_dir() -> Path:
    """Return platform-specific configuration directory with portable local/ fallback."""
    base_root = get_app_dir()
    local_dir = base_root / "local"
    if (local_dir / "config.json").is_file():
        return local_dir

    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    cfg_dir = base / "trafficbox"
    try:
        cfg_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            try:
                os.chmod(cfg_dir, 0o700)
            except OSError:
                pass
        return cfg_dir
    except OSError:
        local_dir.mkdir(parents=True, exist_ok=True)
        return local_dir


@dataclass
class AppConfig:
    """Persistent configuration for the TrafficBox Widget."""

    # Connection
    fritzbox_host: str = "fritz.box"
    upnp_port: int = 49000
    refresh_interval_sec: int = 1
    start_delay_sec: int = 0

    # Optional Fritz!OS Authentication (for Guest Wi-Fi traffic breakdown)
    enable_guest_monitor: bool = False
    fritz_username: str = ""
    fritz_password: str = ""
    bound_box_udn: str = ""  # Unique UDN of the Fritz!Box these credentials belong to
    bound_box_name: str = ""  # Friendly model name of the bound Fritz!Box

    # Optional Local Device (PC) Traffic Monitor
    enable_local_fallback: bool = True
    enable_local_traffic_monitor: bool = False
    show_local_traffic_in_graph: bool = True
    show_local_traffic_in_header: bool = False

    # Window & Behavior
    title: str = "TrafficBox"
    autostart: bool = False
    always_on_top: bool = False
    locked_pos: bool = False
    snap_to_edges: bool = True
    compact_mode: bool = False
    graph_only_mode: bool = False  # True = Obere Zahlen ausblenden, Fokus rein auf den Graphen
    # active_view: "graph" (Live-Graph) or "counters" (Online-Zähler Tabelle)
    active_view: str = "graph"
    switch_up_down: bool = True  # True = Download on top, Upload on bottom
    show_as_bits: bool = False  # False = kB/s & MB/s, True = kbit/s & Mbit/s
    show_peak_rate: bool = True  # True = "X,X% • Peak (60s): ...", False = "X,X%"
    show_guest_rate_labels: bool = True  # True = "Gast: ...", False = hidden in header
    show_session_totals: bool = True
    # footer_counter_mode: "today", "yesterday", "week", "month", "last_month", "session"
    footer_counter_mode: str = "today"
    show_connection_tooltip: bool = True
    opacity: int = 85  # 20..100 %
    widget_width: int = 460
    widget_height: int = 300
    pos_x: int = -1
    pos_y: int = -1
    preferred_screen: str = ""
    screen_offset_x: int = -1
    screen_offset_y: int = -1
    settings_pos_x: int = -1
    settings_pos_y: int = -1
    settings_width: int = 680
    settings_height: int = 540
    health_pos_x: int = -1
    health_pos_y: int = -1
    health_width: int = 540
    health_height: int = 520
    ui_scale_percent: int = 100  # 70..300 %

    @property
    def ui_scale(self) -> float:
        """Return UI scaling factor as float (1.0 = 100%)."""
        return max(0.5, min(3.0, self.ui_scale_percent / 100.0))

    # Scaling & Bandwidth Limits
    # scale_mode: "sqrt" (Wurzel-Skala), "dynamic" (Auto-Peak), "fixed" (Leitungs-Max)
    scale_mode: str = "sqrt"
    auto_link_scale: bool = False
    manual_download_mbps: float = 500.0
    manual_upload_mbps: float = 36.0
    history_seconds: int = 60

    # Diagnostics & Network Health
    enable_ping_graph: bool = True
    ping_endpoint: str = "1.1.1.1"
    enable_ping_history: bool = False
    ping_history_retention_days: int = 90
    ping_history_compress_gaps: bool = True
    show_wan_status_pill: bool = True
    enable_dns_monitor: bool = True
    enable_internet_health: bool = True
    health_probe_interval_sec: int = 30
    health_ip_mode: str = "auto"  # "auto", "ipv4_only", "dual_stack"
    health_uncached_dns: bool = True
    debug_logging: bool = False

    # Colors
    download_color: str = "#FFEA00"
    upload_color: str = "#4A5CFF"
    guest_download_color: str = "#00E676"
    guest_upload_color: str = "#FF9100"
    ping_color: str = "#00E5FF"
    jitter_color: str = "#FF9100"
    background_color: str = "#1C2428"
    border_color: str = "#5E616C"
    grid_color: str = "#32383D"
    title_color: str = "#E0E4E8"

    def sanitize(self) -> None:
        """Validate, coerce types and clamp ranges for all configuration attributes."""
        # Strings with strict host validation fallbacks
        if is_valid_host(self.fritzbox_host):
            self.fritzbox_host = self.fritzbox_host.strip()
        else:
            self.fritzbox_host = "fritz.box"

        if is_valid_host(self.ping_endpoint):
            self.ping_endpoint = self.ping_endpoint.strip()
        else:
            self.ping_endpoint = "1.1.1.1"

        # Validate hex colors (prevents stylesheet injection via tampered config.json)
        defaults = AppConfig()
        color_fields = (
            "download_color", "upload_color", "guest_download_color", "guest_upload_color",
            "ping_color", "jitter_color", "background_color", "border_color",
            "grid_color", "title_color",
        )
        for c_field in color_fields:
            c_val = getattr(self, c_field, "")
            if not isinstance(c_val, str) or not _HEX_COLOR_RE.match(c_val.strip()):
                setattr(self, c_field, getattr(defaults, c_field))
            else:
                setattr(self, c_field, c_val.strip().upper())

        # Enums
        if self.scale_mode not in ("sqrt", "dynamic", "fixed"):
            self.scale_mode = "sqrt"
        if self.active_view not in ("graph", "counters"):
            self.active_view = "graph"
        if self.footer_counter_mode not in ("today", "yesterday", "week", "month", "last_month", "session"):
            self.footer_counter_mode = "today"
        if self.health_ip_mode not in ("auto", "ipv4_only", "dual_stack"):
            self.health_ip_mode = "auto"

        # Safe int helper
        def _safe_int(val: object, default: int, min_val: int, max_val: int) -> int:
            try:
                num = int(val)  # type: ignore[arg-type]
                return max(min_val, min(max_val, num))
            except (ValueError, TypeError):
                return default

        self.upnp_port = _safe_int(self.upnp_port, 49000, 1, 65535)
        self.refresh_interval_sec = _safe_int(self.refresh_interval_sec, 1, 1, 60)
        self.start_delay_sec = _safe_int(self.start_delay_sec, 0, 0, 120)
        self.opacity = _safe_int(self.opacity, 85, 20, 100)
        self.widget_width = _safe_int(self.widget_width, 460, 200, 3840)
        self.widget_height = _safe_int(self.widget_height, 300, 80, 2160)
        self.pos_x = _safe_int(self.pos_x, -1, -20000, 20000)
        self.pos_y = _safe_int(self.pos_y, -1, -20000, 20000)
        self.preferred_screen = str(self.preferred_screen or "").strip()[:256]
        self.screen_offset_x = _safe_int(self.screen_offset_x, -1, -1, 20000)
        self.screen_offset_y = _safe_int(self.screen_offset_y, -1, -1, 20000)
        self.settings_pos_x = _safe_int(self.settings_pos_x, -1, -10000, 10000)
        self.settings_pos_y = _safe_int(self.settings_pos_y, -1, -10000, 10000)
        self.settings_width = _safe_int(self.settings_width, 680, 500, 3840)
        self.settings_height = _safe_int(self.settings_height, 540, 400, 2160)
        self.health_pos_x = _safe_int(self.health_pos_x, -1, -10000, 10000)
        self.health_pos_y = _safe_int(self.health_pos_y, -1, -10000, 10000)
        self.health_width = _safe_int(self.health_width, 540, 420, 3840)
        self.health_height = _safe_int(self.health_height, 520, 360, 2160)
        self.ui_scale_percent = _safe_int(self.ui_scale_percent, 100, 70, 300)
        self.ui_scale_percent = int(round(self.ui_scale_percent / 5.0)) * 5
        self.history_seconds = _safe_int(self.history_seconds, 60, 10, 600)
        self.health_probe_interval_sec = _safe_int(self.health_probe_interval_sec, 30, 10, 120)
        try:
            ret_days = int(self.ping_history_retention_days)
        except (ValueError, TypeError):
            ret_days = 90
        if ret_days == 0:
            self.ping_history_retention_days = 0
        else:
            self.ping_history_retention_days = max(30, min(3650, ret_days))

        # Safe float helper
        def _safe_float(val: object, default: float, min_val: float, max_val: float) -> float:
            try:
                num = float(val)  # type: ignore[arg-type]
                return max(min_val, min(max_val, num))
            except (ValueError, TypeError):
                return default

        self.manual_download_mbps = _safe_float(self.manual_download_mbps, 500.0, 1.0, 10000.0)
        self.manual_upload_mbps = _safe_float(self.manual_upload_mbps, 36.0, 0.5, 10000.0)

        # Booleans: ensure true boolean values
        bool_fields = (
            "enable_guest_monitor", "enable_local_fallback", "enable_local_traffic_monitor",
            "show_local_traffic_in_graph", "show_local_traffic_in_header", "autostart",
            "always_on_top", "locked_pos", "snap_to_edges", "compact_mode", "graph_only_mode",
            "switch_up_down", "show_as_bits", "show_peak_rate", "show_guest_rate_labels",
            "show_session_totals", "show_connection_tooltip", "auto_link_scale",
            "enable_ping_graph", "enable_ping_history", "ping_history_compress_gaps",
            "show_wan_status_pill", "enable_dns_monitor",
            "enable_internet_health", "health_uncached_dns", "debug_logging",
        )
        for b_field in bool_fields:
            val = getattr(self, b_field, False)
            if not isinstance(val, bool):
                if isinstance(val, str):
                    setattr(self, b_field, val.lower() in ("true", "1", "yes"))
                elif isinstance(val, (int, float)):
                    setattr(self, b_field, bool(val))
                else:
                    setattr(self, b_field, False)

    @classmethod
    def config_file_path(cls) -> Path:
        """Return full path to the JSON config file."""
        return get_config_dir() / "config.json"

    @classmethod
    def load(cls) -> AppConfig:
        """Load configuration from disk and apply environment variable overrides."""
        dotenv_vals = read_dotenv_file()
        cfg = cls()
        path = cls.config_file_path()
        if path.is_file():
            try:
                raw_data = json.loads(path.read_text(encoding="utf-8"))
                valid_keys = {f.name for f in fields(cls)}
                for key, value in raw_data.items():
                    if key in valid_keys:
                        setattr(cfg, key, value)
                if "ui_scale" in raw_data and "ui_scale_percent" not in raw_data:
                    try:
                        cfg.ui_scale_percent = int(round(float(raw_data["ui_scale"]) * 100.0))
                    except (ValueError, TypeError):
                        pass
                # Transparently decrypt stored password if encrypted
                cfg.fritz_password = decrypt_secret(cfg.fritz_password)
            except (OSError, json.JSONDecodeError) as exc:
                _log_warn(f"[WARN] Konnte Konfiguration nicht laden ({path}): {exc}")

        # Environment variable overrides (.env kept isolated from os.environ)
        env_host = os.environ.get("FRITZBOX_HOST") or dotenv_vals.get("FRITZBOX_HOST")
        if env_host:
            cfg.fritzbox_host = env_host.strip()
        env_port = os.environ.get("FRITZBOX_UPNP_PORT") or dotenv_vals.get("FRITZBOX_UPNP_PORT")
        if env_port:
            try:
                cfg.upnp_port = int(env_port)
            except ValueError:
                pass
        env_user = os.environ.get("FRITZBOX_USERNAME") or dotenv_vals.get("FRITZBOX_USERNAME")
        if env_user and not cfg.fritz_username:
            cfg.fritz_username = env_user.strip()
        env_pass = os.environ.get("FRITZBOX_PASSWORD") or dotenv_vals.get("FRITZBOX_PASSWORD")
        if env_pass and not cfg.fritz_password:
            cfg.fritz_password = env_pass
            cfg.enable_guest_monitor = True

        cfg.sanitize()
        return cfg

    def save(self, target_path: Path | None = None) -> None:
        """Save current configuration atomically to disk with encrypted credentials and 0600 perms."""
        path = target_path or self.config_file_path()
        tmp_path: Path | None = None
        try:
            data = asdict(self)
            if data.get("fritz_password"):
                data["fritz_password"] = encrypt_secret(self.fritz_password)
            payload_text = json.dumps(data, indent=2, ensure_ascii=False)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".config_", suffix=".tmp", dir=path.parent)
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload_text)
            if sys.platform != "win32":
                os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, path)
            tmp_path = None
        except OSError as exc:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            _log_warn(f"[ERROR] Konnte Konfiguration nicht speichern ({path}): {exc}")

    def reset_defaults(self) -> None:
        """Reset all settings back to default values."""
        defaults = AppConfig()
        for field_info in fields(AppConfig):
            setattr(self, field_info.name, getattr(defaults, field_info.name))
