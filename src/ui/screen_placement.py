"""Screen identity, visibility checks, and multi-monitor widget placement helpers."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QPoint, QRect, QSize
from PySide6.QtGui import QScreen


def get_screen_id(screen: QScreen) -> str:
    """Build a stable identifier for a QScreen using hardware metadata with OS name fallback."""
    mfr = (screen.manufacturer() or "").strip()
    model = (screen.model() or "").strip()
    serial = (screen.serialNumber() or "").strip()
    if model or serial:
        return f"{mfr}|{model}|{serial}"
    return (screen.name() or "").strip()


def find_screen_by_id(screens: Sequence[QScreen], preferred_id: str) -> QScreen | None:
    """Find a matching QScreen by hardware screen ID, falling back to OS screen name."""
    target = (preferred_id or "").strip()
    if not target:
        return None
    for screen in screens:
        if get_screen_id(screen) == target:
            return screen
    for screen in screens:
        if (screen.name() or "").strip() == target:
            return screen
    return None


def clamp_pos_to_rect(pos: QPoint, size: QSize, avail: QRect) -> QPoint:
    """Clamp top-left position so the widget fits within the available screen geometry."""
    max_x = max(avail.left(), avail.right() - size.width() + 1)
    max_y = max(avail.top(), avail.bottom() - size.height() + 1)
    x = max(avail.left(), min(max_x, pos.x()))
    y = max(avail.top(), min(max_y, pos.y()))
    return QPoint(x, y)


def is_rect_meaningfully_visible(
    rect: QRect,
    screens: Sequence[QScreen],
    min_overlap_px: int = 40,
) -> bool:
    """Return True if at least one active screen overlaps rect by >= min_overlap_px."""
    req_w = min(min_overlap_px, max(1, rect.width()))
    req_h = min(min_overlap_px, max(1, rect.height()))
    for screen in screens:
        inter = screen.availableGeometry().intersected(rect)
        if inter.width() >= req_w and inter.height() >= req_h:
            return True
    return False


def default_position_for_screen(screen: QScreen, size: QSize, margin: int = 24) -> QPoint:
    """Return the default bottom-right position on the given screen."""
    avail = screen.availableGeometry()
    raw = QPoint(avail.right() - size.width() - margin, avail.bottom() - size.height() - margin)
    return clamp_pos_to_rect(raw, size, avail)


def resolve_widget_placement(
    screens: Sequence[QScreen],
    primary_screen: QScreen | None,
    size: QSize,
    *,
    pos_x: int,
    pos_y: int,
    preferred_screen: str = "",
    screen_offset_x: int = -1,
    screen_offset_y: int = -1,
) -> tuple[QPoint | None, bool]:
    """Resolve target widget position and whether a temporary fallback screen is active."""
    if not screens and primary_screen is None:
        return (None, False)

    fallback_screen = primary_screen or (screens[0] if screens else None)
    pref_id = (preferred_screen or "").strip()

    if pref_id:
        pref_screen = find_screen_by_id(screens, pref_id)
        if pref_screen is not None:
            avail = pref_screen.availableGeometry()
            if screen_offset_x >= 0 and screen_offset_y >= 0:
                raw = QPoint(avail.x() + screen_offset_x, avail.y() + screen_offset_y)
            else:
                raw = QPoint(pos_x, pos_y)
            return (clamp_pos_to_rect(raw, size, avail), False)
        if fallback_screen is not None:
            return (default_position_for_screen(fallback_screen, size), True)
        return (None, False)

    if pos_x != -1 or pos_y != -1:
        raw = QPoint(pos_x, pos_y)
        if is_rect_meaningfully_visible(QRect(raw, size), screens):
            return (raw, False)

    if fallback_screen is not None:
        return (default_position_for_screen(fallback_screen, size), False)
    return (None, False)
