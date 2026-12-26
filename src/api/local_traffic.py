"""Cross-platform local network interface traffic monitor (Linux & Windows).

Measures instantaneous bytes sent and received by the local machine's active
network adapter(s) using only the Python standard library.
"""

from __future__ import annotations

from pathlib import Path
import sys
import time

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
_LINUX_ARPHRD_NONE: int = 65534
_WINDOWS_TUNNEL_IF_TYPES: tuple[int, ...] = (53, 131)  # IF_TYPE_PROP_VIRTUAL, IF_TYPE_TUNNEL

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _MIB_IF_ROW2(ctypes.Structure):
        _fields_ = [
            ("InterfaceLuid", ctypes.c_uint64),
            ("InterfaceIndex", wintypes.DWORD),
            ("InterfaceGuid", ctypes.c_byte * 16),
            ("Alias", wintypes.WCHAR * 257),
            ("Description", wintypes.WCHAR * 257),
            ("PhysicalAddressLength", wintypes.ULONG),
            ("PhysicalAddress", ctypes.c_byte * 32),
            ("PermanentPhysicalAddress", ctypes.c_byte * 32),
            ("Mtu", wintypes.ULONG),
            ("Type", wintypes.DWORD),
            ("TunnelType", ctypes.c_int),
            ("MediaType", ctypes.c_int),
            ("PhysicalMediumType", ctypes.c_int),
            ("AccessType", ctypes.c_int),
            ("DirectionType", ctypes.c_int),
            ("InterfaceAndOperStatusFlags", ctypes.c_byte),
            ("OperStatus", ctypes.c_int),
            ("AdminStatus", ctypes.c_int),
            ("MediaConnectState", ctypes.c_int),
            ("NetworkGuid", ctypes.c_byte * 16),
            ("ConnectionType", ctypes.c_int),
            ("TransmitLinkSpeed", ctypes.c_uint64),
            ("ReceiveLinkSpeed", ctypes.c_uint64),
            ("InOctets", ctypes.c_uint64),
            ("InUcastPkts", ctypes.c_uint64),
            ("InNUcastPkts", ctypes.c_uint64),
            ("InDiscards", ctypes.c_uint64),
            ("InErrors", ctypes.c_uint64),
            ("InUnknownProtos", ctypes.c_uint64),
            ("InUcastOctets", ctypes.c_uint64),
            ("InMulticastOctets", ctypes.c_uint64),
            ("InBroadcastOctets", ctypes.c_uint64),
            ("OutOctets", ctypes.c_uint64),
            ("OutUcastPkts", ctypes.c_uint64),
            ("OutNUcastPkts", ctypes.c_uint64),
            ("OutDiscards", ctypes.c_uint64),
            ("OutErrors", ctypes.c_uint64),
            ("OutUcastOctets", ctypes.c_uint64),
            ("OutMulticastOctets", ctypes.c_uint64),
            ("OutBroadcastOctets", ctypes.c_uint64),
            ("OutQLen", ctypes.c_uint64),
        ]

    class _MIB_IF_TABLE2(ctypes.Structure):
        _fields_ = [
            ("NumEntries", wintypes.ULONG),
            ("Table", _MIB_IF_ROW2 * 1),
        ]


def _read_windows_adapter_bytes() -> tuple[int, int, bool]:
    """Read cumulative in/out octets from active non-loopback network adapters on Windows."""
    try:
        iphlpapi = ctypes.windll.iphlpapi
        iphlpapi.GetIfTable2.argtypes = [ctypes.POINTER(ctypes.POINTER(_MIB_IF_TABLE2))]
        iphlpapi.GetIfTable2.restype = wintypes.ULONG
        iphlpapi.FreeMibTable.argtypes = [ctypes.c_void_p]
        iphlpapi.FreeMibTable.restype = None
        p_table = ctypes.POINTER(_MIB_IF_TABLE2)()
        ret = iphlpapi.GetIfTable2(ctypes.byref(p_table))
        if ret != 0 or not p_table:
            return 0, 0, False

        try:
            table = p_table.contents
            row_array = ctypes.cast(ctypes.byref(table.Table), ctypes.POINTER(_MIB_IF_ROW2))
            phys_in = 0
            phys_out = 0
            phys_found = False
            tunnel_in = 0
            tunnel_out = 0
            tunnel_found = False

            for i in range(table.NumEntries):
                row = row_array[i]
                # OperStatus == 1 is IfOperStatusUp; Type 24 is IF_TYPE_SOFTWARE_LOOPBACK
                if row.OperStatus == 1 and row.Type != 24:
                    desc = f"{row.Alias} {row.Description}".lower()
                    is_tunnel = (row.Type in _WINDOWS_TUNNEL_IF_TYPES) or any(
                        kw in desc for kw in _WINDOWS_VPN_KEYWORDS
                    )
                    if is_tunnel:
                        tunnel_in += row.InOctets
                        tunnel_out += row.OutOctets
                        tunnel_found = True
                    else:
                        phys_in += row.InOctets
                        phys_out += row.OutOctets
                        phys_found = True

            if phys_found:
                return phys_in, phys_out, True
            return tunnel_in, tunnel_out, tunnel_found
        finally:
            iphlpapi.FreeMibTable(p_table)
    except Exception:
        return 0, 0, False


def _is_linux_tunnel_iface(iface: str, sys_net_dir: Path | None = None) -> bool:
    """Return True if a Linux network interface is a VPN/WireGuard/TUN tunnel."""
    lower_name = iface.lower()
    if any(lower_name.startswith(prefix) for prefix in _LINUX_VPN_PREFIXES):
        return True

    net_root = sys_net_dir or Path("/sys/class/net")
    iface_dir = net_root / iface
    if not iface_dir.exists():
        return False

    try:
        uevent = (iface_dir / "uevent").read_text(encoding="utf-8", errors="ignore").lower()
        if "devtype=wireguard" in uevent:
            return True
    except OSError:
        pass

    try:
        arp_type = int((iface_dir / "type").read_text(encoding="utf-8").strip())
        if arp_type == _LINUX_ARPHRD_NONE and not lower_name.startswith("wwan"):
            return True
    except (OSError, ValueError):
        pass

    return False


def _read_linux_adapter_bytes(
    proc_dev_path: Path | None = None,
    sys_net_dir: Path | None = None,
) -> tuple[int, int, bool]:
    """Read cumulative received/transmitted bytes from /proc/net/dev on Linux.

    Avoids double-counting VPN/tunnel traffic by summing only physical interfaces
    whenever at least one physical interface is present.
    """
    dev_file = proc_dev_path or Path("/proc/net/dev")
    try:
        phys_in = 0
        phys_out = 0
        phys_found = False
        tunnel_in = 0
        tunnel_out = 0
        tunnel_found = False
        with open(dev_file, "r", encoding="utf-8") as f:
            for line in f:
                if ":" not in line:
                    continue
                iface, data = line.split(":", 1)
                iface = iface.strip()
                # Skip loopback and virtual virtualization interfaces
                if iface == "lo" or iface.startswith(("veth", "docker", "virbr", "br-")):
                    continue
                fields = data.split()
                if len(fields) >= 9:
                    rx_bytes = int(fields[0])
                    tx_bytes = int(fields[8])
                    if _is_linux_tunnel_iface(iface, sys_net_dir=sys_net_dir):
                        tunnel_in += rx_bytes
                        tunnel_out += tx_bytes
                        tunnel_found = True
                    else:
                        phys_in += rx_bytes
                        phys_out += tx_bytes
                        phys_found = True
        if phys_found:
            return phys_in, phys_out, True
        return tunnel_in, tunnel_out, tunnel_found
    except Exception:
        return 0, 0, False


class LocalTrafficMonitor:
    """Calculates instantaneous transfer rates for the local machine in bytes/sec."""

    def __init__(self) -> None:
        self._last_time: float | None = None
        self._last_in_bytes: int = 0
        self._last_out_bytes: int = 0
        self._initialized: bool = False
        self._session_rx: int = 0
        self._session_tx: int = 0

    @property
    def session_bytes_received(self) -> int:
        """Return cumulative received bytes since widget start or last reset."""
        return self._session_rx

    @property
    def session_bytes_sent(self) -> int:
        """Return cumulative sent bytes since widget start or last reset."""
        return self._session_tx

    def reset_session_counters(self) -> None:
        """Reset cumulative local session byte counters to zero."""
        self._session_rx = 0
        self._session_tx = 0

    def fetch_rates_bps(self) -> tuple[float, float, bool]:
        """Return (download_bps, upload_bps, is_success)."""
        if sys.platform == "win32":
            in_bytes, out_bytes, ok = _read_windows_adapter_bytes()
        else:
            in_bytes, out_bytes, ok = _read_linux_adapter_bytes()

        if not ok:
            return 0.0, 0.0, False

        now = time.monotonic()
        if not self._initialized or self._last_time is None:
            self._last_time = now
            self._last_in_bytes = in_bytes
            self._last_out_bytes = out_bytes
            self._initialized = True
            return 0.0, 0.0, True

        dt = max(0.1, now - self._last_time)
        delta_in = in_bytes - self._last_in_bytes
        delta_out = out_bytes - self._last_out_bytes

        self._last_time = now
        self._last_in_bytes = in_bytes
        self._last_out_bytes = out_bytes

        # Guard against adapter reset or wrap-around
        if delta_in < 0 or delta_out < 0:
            return 0.0, 0.0, True

        self._session_rx += delta_in
        self._session_tx += delta_out

        down_bps = float(delta_in) / dt
        up_bps = float(delta_out) / dt
        return down_bps, up_bps, True
