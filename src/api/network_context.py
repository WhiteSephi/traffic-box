"""Privacy-friendly network context classification (Home LAN vs. Remote/Homespot vs. VPN)."""

from __future__ import annotations

from pathlib import Path
import socket
import subprocess
import sys

NETWORK_MODE_LOCAL: str = "local"
NETWORK_MODE_REMOTE: str = "remote"
NETWORK_MODE_VPN: str = "vpn"
NETWORK_MODE_UNKNOWN: str = "unknown"

VALID_NETWORK_MODES: tuple[str, ...] = (
    NETWORK_MODE_LOCAL,
    NETWORK_MODE_REMOTE,
    NETWORK_MODE_VPN,
    NETWORK_MODE_UNKNOWN,
)

NETWORK_MODE_LABELS: dict[str, str] = {
    NETWORK_MODE_LOCAL: "Heimnetz",
    NETWORK_MODE_REMOTE: "Unterwegs",
    NETWORK_MODE_VPN: "VPN / Tunnel",
    NETWORK_MODE_UNKNOWN: "Unbekannt",
}

_LINUX_VPN_PREFIXES: tuple[str, ...] = (
    "wg",
    "tun",
    "tap",
    "tailscale",
    "zt",
    "nordlynx",
    "mullvad",
    "proton",
    "utun",
)
_WINDOWS_VPN_KEYWORDS: tuple[str, ...] = (
    "wireguard",
    "wintun",
    "openvpn",
    "tailscale",
    "zerotier",
    "nordlynx",
    "mullvad",
    "proton",
    "tap-windows",
    "vpn",
)
_LINUX_IFF_UP: int = 0x1
_LINUX_IFF_LOOPBACK: int = 0x8
_LINUX_ARPHRD_NONE: int = 65534


def normalize_network_mode(mode: str | None) -> str:
    """Normalize a network mode string to one of the known constants."""
    val = (mode or "").strip().lower()
    if val in VALID_NETWORK_MODES:
        return val
    return NETWORK_MODE_UNKNOWN


def format_network_mode(mode: str | None) -> str:
    """Return a concise German UI label for a stored network mode."""
    return NETWORK_MODE_LABELS.get(normalize_network_mode(mode), "Unbekannt")


def _has_linux_vpn_interface(sys_net_dir: Path | None = None) -> bool:
    """Inspect /sys/class/net for active WireGuard/TUN/VPN interfaces (zero subprocesses)."""
    net_root = sys_net_dir or Path("/sys/class/net")
    try:
        entries = list(net_root.iterdir())
    except OSError:
        return False

    for iface_dir in entries:
        name = iface_dir.name
        lower_name = name.lower()
        if lower_name == "lo":
            continue

        try:
            flags_raw = (iface_dir / "flags").read_text(encoding="utf-8").strip()
            flags = int(flags_raw, 16)
        except (OSError, ValueError):
            continue

        if not (flags & _LINUX_IFF_UP) or (flags & _LINUX_IFF_LOOPBACK):
            continue

        # 1. Explicit kernel DEVTYPE=wireguard (catches custom profile names like "Fritz@Home")
        try:
            uevent = (iface_dir / "uevent").read_text(encoding="utf-8", errors="ignore").lower()
            if "devtype=wireguard" in uevent:
                return True
        except OSError:
            pass

        # 2. Layer-3 tunnel interfaces (ARPHRD_NONE = 65534, e.g. WireGuard, tun0, tailscale0)
        try:
            arp_type = int((iface_dir / "type").read_text(encoding="utf-8").strip())
            if arp_type == _LINUX_ARPHRD_NONE and not lower_name.startswith("wwan"):
                return True
        except (OSError, ValueError):
            pass

        # 3. Well-known VPN interface name prefixes
        if any(lower_name.startswith(prefix) for prefix in _LINUX_VPN_PREFIXES):
            return True

    return False


def _has_windows_vpn_interface() -> bool:
    """Inspect active OS interface names on Windows via stdlib socket.if_nameindex()."""
    if_nameindex = getattr(socket, "if_nameindex", None)
    if if_nameindex is None:
        return False
    try:
        for _idx, name in if_nameindex():
            lower_name = str(name).lower()
            if any(kw in lower_name for kw in _WINDOWS_VPN_KEYWORDS):
                return True
    except OSError:
        return False
    return False


def has_active_vpn_interface(sys_net_dir: Path | None = None) -> bool:
    """Return True if an active VPN/WireGuard/TUN network interface is detected on this host."""
    if sys_net_dir is not None or sys.platform.startswith("linux"):
        return _has_linux_vpn_interface(sys_net_dir=sys_net_dir)
    if sys.platform == "win32":
        return _has_windows_vpn_interface()
    return False


def parse_nmcli_metered_output(output: str) -> bool:
    """Return True if any connected NetworkManager device reports metered=yes (or yes (guessed))."""
    if not output:
        return False
    connected = False
    metered = False
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            if connected and metered:
                return True
            connected = False
            metered = False
            continue
        upper = line.upper()
        if upper.startswith("GENERAL.STATE:"):
            val = line.split(":", 1)[1].strip()
            connected = val.startswith("100")
        elif upper.startswith("GENERAL.METERED:"):
            val = line.split(":", 1)[1].strip().lower()
            metered = val.startswith("yes") or val.startswith("ja")
    return connected and metered


def _has_linux_mobile_interface(sys_net_dir: Path | None = None) -> bool:
    """Return True if an active WWAN/cellular or USB-tethering interface is UP on Linux."""
    net_root = sys_net_dir or Path("/sys/class/net")
    try:
        entries = list(net_root.iterdir())
    except OSError:
        return False

    for iface_dir in entries:
        lower_name = iface_dir.name.lower()
        if not lower_name.startswith(("wwan", "rmnet", "usb", "rndis")):
            continue
        try:
            flags = int((iface_dir / "flags").read_text(encoding="utf-8").strip(), 16)
        except (OSError, ValueError):
            continue
        if (flags & _LINUX_IFF_UP) and not (flags & _LINUX_IFF_LOOPBACK):
            return True
    return False


def _is_linux_metered(sys_net_dir: Path | None = None) -> bool:
    """Detect mobile hotspot / metered connection locally on Linux via sysfs & NetworkManager."""
    if _has_linux_mobile_interface(sys_net_dir=sys_net_dir):
        return True
    if sys_net_dir is not None:
        return False
    try:
        proc = subprocess.run(
            ["nmcli", "-t", "-f", "GENERAL.STATE,GENERAL.METERED", "dev", "show"],
            capture_output=True,
            text=True,
            timeout=1.2,
            env={"LC_ALL": "C", "PATH": "/usr/local/bin:/usr/bin:/bin"},
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            return parse_nmcli_metered_output(proc.stdout)
    except (OSError, subprocess.SubprocessError):
        pass
    return False


def _is_windows_metered() -> bool:
    """Detect metered / mobile hotspot connection on Windows via WinRT ConnectionCost."""
    try:
        ps_cmd = (
            "[void][Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime];"
            "$p=[Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile();"
            "if($p){$c=$p.GetConnectionCost();if($c.NetworkCostType -ne 'Unrestricted' -or $c.Roaming){'1'}else{'0'}}else{'0'}"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=2.0,
            creationflags=creationflags,
            check=False,
        )
        return proc.returncode == 0 and proc.stdout.strip().endswith("1")
    except (OSError, subprocess.SubprocessError):
        return False


def is_metered_connection(sys_net_dir: Path | None = None) -> bool:
    """Return True if the OS flags the active internet connection as metered / mobile hotspot."""
    if sys_net_dir is not None or sys.platform.startswith("linux"):
        return _is_linux_metered(sys_net_dir=sys_net_dir)
    if sys.platform == "win32":
        return _is_windows_metered()
    return False


def classify_network_mode(
    *,
    box_reachable: bool,
    is_local_fallback: bool,
    vpn_active: bool,
    is_foreign_box: bool = False,
    recent_home_box_outage: bool = False,
) -> str:
    """Classify current network context without storing SSIDs, hostnames, or IPs."""
    if vpn_active:
        return NETWORK_MODE_VPN
    if is_foreign_box:
        return NETWORK_MODE_REMOTE
    if recent_home_box_outage and not box_reachable:
        return NETWORK_MODE_LOCAL
    if is_local_fallback or not box_reachable:
        return NETWORK_MODE_REMOTE
    return NETWORK_MODE_LOCAL
