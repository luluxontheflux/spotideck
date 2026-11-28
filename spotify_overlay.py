#!/usr/bin/env python3
"""
SpotiDeck overlay: show the real Spotify desktop window over the game.

No browser at all. The already-running Spotify Flatpak (with Spicetify) is
forced onto XWayland and its real X11 window is handed to gamescope:

  * GAMESCOPE_EXTERNAL_OVERLAY on the host -> gamescope paints it on the
    external-overlay plane (zpos 2): above the game *and* above the Steam
    library (base plane, zpos 0), but **below** the interactive overlay
    plane (zpos 3) used by Steam's QAM / menu / notifications. So the panel
    stays visible behind Steam's UI instead of being unmapped, and Steam's
    menu is never covered by Spotify.
  * The host keeps the *X* pointer input: it is an override-redirect window
    on top of the X stack, so Xwayland delivers clicks to the reparented
    Spotify child. While the pointer is over the panel the host also takes
    gamescope's overlay slot + STEAM_INPUT_FOCUS (zpos 3), which is what makes
    gamescope route the real (Wayland) pointer to it while a game is running.
    Outside the panel the atoms are removed again so the game keeps keyboard
    and controller focus.

Panel geometry. gamescope fit-scales every STEAM_OVERLAY window to the output
(scale = min(nested/window) * outputScale), so a smaller window is always
blown back up to touch two edges and its X position is ignored (it is
centred) -- that is why the old version could not have margins on all four
sides and why the pointer mapping drifted.

We therefore use a *host* window that is exactly the nested size at (0,0):
scale = 1 and offset = 0, so the pointer mapping is the identity. The real
Spotify window is reparented *inside* that host, at the panel rectangle
(90% x 90%, centred). gamescope composites the host's pixmap, which includes
the reparented child (verified with XComposite), and Xwayland routes pointer
events to the child at the right coordinates.

The host is ARGB and paints the 45% black dim itself; gamescope ignores
XShape, so the margins must be real transparent pixels, not a shape. The
panel itself is rectangular (the 24-bit Spotify child cannot be clipped
without a shape).

No DRM, no web login, no extra RAM.

The backend is started by the *system* plugin_loader service, so it has no
DISPLAY/XAUTHORITY of its own. Everything is resolved through
spotify_backend._graphical_env(), which asks the running Steam client which X
display is actually active (Desktop Mode vs gamescope Gaming Mode).
"""

import ctypes
import json
import logging
import math
import os
import re
import select
import signal
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import List, Optional, Tuple

import spotify_backend as sb

# ── Paths / logging ────────────────────────────────────────────────────────
DATA_DIR = Path(
    os.environ.get("DECKY_PLUGIN_SETTINGS_DIR", "/home/deck/homebrew/settings/SpotiDeck")
)
DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = DATA_DIR / "overlay.log"
GEOM_FILE = DATA_DIR / "overlay.geom.json"
DIM_PID_FILE = DATA_DIR / "dim.pid"
DIM_XID_FILE = DATA_DIR / "dim.xid"
HOST_FILE = DATA_DIR / "host.xid"

logging.basicConfig(
    filename=LOG_FILE,
    level=logging.DEBUG,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger(__name__)

ATOM_EXTERNAL = "GAMESCOPE_EXTERNAL_OVERLAY"
ATOM_OVERLAY = "STEAM_OVERLAY"
ATOM_INPUT = "STEAM_INPUT_FOCUS"
ATOM_OPACITY = "_NET_WM_WINDOW_OPACITY"
ATOM_HOST = "SPOTIDECK_HOST"

# Just below OPAQUE (0xffffffff) so Steam's own overlay always outranks us.
OVERLAY_OPACITY = 0xFEFFFFFF

# Panel: 90% of the nested surface in both directions, centred. The host
# window is fullscreen at (0,0) (scale 1, pointer identity); only the child
# and the XShape are inset, so we get margins on all four sides.
PANEL_WIDTH_RATIO = 0.90
PANEL_HEIGHT_RATIO = 0.90
PANEL_MIN_WIDTH = 800
PANEL_MIN_HEIGHT = 600
CORNER_RADIUS = 12
DIM_OPACITY = 0.55

# The dim is painted by the host itself (per-pixel ARGB alpha). gamescope
# ignores XShape, so a shaped window shows opaque garbage outside the shape.
HOST_DIM_ALPHA = 0.45
HOST_DIM_PIXEL = int(round(HOST_DIM_ALPHA * 0xFF)) << 24  # premultiplied black

# Steam's own overlay (QAM, OSK, Steam menu) lives on zpos 3, our panel on
# zpos 2, so Steam always wins without hiding Spotify.
STEAM_APP_ID = 769
# Used only by the B-button guard: a QAM that grabs input means B belongs to
# Steam, not to us.
STEAM_OVERLAY_MIN_WIDTH_RATIO = 0.9
STEAM_OVERLAY_OPEN_OPACITY = 0x80000000

BTN_EAST = 0x131   # gamepad B (0x130 is BTN_SOUTH/A — do not swap them)
BTN_LEFT = 0x110   # mouse / trackpad click
REL_WHEEL = 0x08

# The Deck's built-in controller is only readable through hidraw: Steam keeps
# it for itself and does not feed any evdev node in the library. These are the
# same tables as Steamcord's tested input_watch.py.
HID_VENDOR_VALVE = 0x28DE
HID_DECK_PRODUCTS = {0x1205}
HID_TRITON_PRODUCTS = {0x1302, 0x1303, 0x1304, 0x1305}
HID_DECK_STATE = 0x09
HID_TRITON_STATE_REPORTS = {0x42, 0x45, 0x47}

# Bumped on every behaviour change: the Decky log then says exactly which
# build is running, instead of us guessing from timestamps.
BUILD = "2026-11-28.36"

_env_cache: Tuple[float, dict] = (0.0, {})
_state_lock = threading.RLock()
_xid: Optional[int] = None          # host overlay window (fullscreen)
_spotify_xid: Optional[int] = None  # real Spotify window (child of the host)
_host_xid: Optional[int] = None
_host_cmap = 0                        # ARGB colormap owned by the host
_host_dpy = None                    # persistent X connection owning the host
_host_token = ((os.getpid() * 2654435761 + int(time.time())) & 0x3FFFFFFF) or 1
_saved_geom: Optional[Tuple[int, int, int, int]] = None
_shown = False
_game_app = 0                       # app focused under the panel (learned)
_target_geom: Tuple[int, int, int, int] = (0, 0, 0, 0)
_input_grabbed = False              # host currently holds gamescope input focus

_watch_stop = threading.Event()
_watch_thread: Optional[threading.Thread] = None
_root_w = 0
_last_diag = 0.0

# Input bridge. Clicks are injected into Spotify over CDP (the same channel as
# the Like button): an X pointer grab owned by a Proton/Wine game redirects
# Xwayland clicks away from the reparented child, so native X delivery is not
# reliable in game. The X grab below only exists to *suppress* the duplicate
# native click when X delivery does work.
_x_grab_rc = -1                     # last XGrabPointer result (-1 = not tried)
_yielded = False                    # Steam UI up: panel opacity 0 (still live)
_steam_qam = False                  # library only: Steam QAM/menu is open
_steam_btn = ""                     # which Steam UI button opened it ("qam"/"steam")
_in_game = False                    # a game runs under the panel (not the library)
_library_since = 0.0                # when the library was first seen (debounce)
_cdp_view: Optional[Tuple[int, int]] = None
_cdp_view_at = 0.0
_last_b = 0.0
_last_steam = 0.0                  # debounce for the Steam/QAM buttons
_last_click = 0.0
_left_down = False                  # debounce across evdev + hidraw
_left_pt: Optional[Tuple[float, float]] = None
_cdp_focus_emu = False


# ── Environment / mode ─────────────────────────────────────────────────────
def _env() -> dict:
    """Resolved DISPLAY/XAUTHORITY for the active session (cached ~2 s)."""
    global _env_cache
    now = time.time()
    if _env_cache[1] and now - _env_cache[0] < 2.0:
        return _env_cache[1]
    try:
        env = sb._graphical_env()
    except Exception:
        env = os.environ.copy()
    _env_cache = (now, env)
    return env


def _in_gaming_mode() -> bool:
    """True when a gamescope compositor is running (comm may be gamescope-wl)."""
    try:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                comm = (entry / "comm").read_text().strip()
            except OSError:
                continue
            if comm.startswith("gamescope"):
                return True
    except Exception:
        pass
    return False


# ── X11 helpers ────────────────────────────────────────────────────────────
def _xdotool(*args: str) -> str:
    try:
        return subprocess.check_output(
            ["xdotool", *args],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
            env=_env(),
        )
    except Exception:
        return ""


def _xprop(xid: int, prop: str) -> str:
    try:
        return subprocess.check_output(
            ["xprop", "-id", str(xid), prop],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
            env=_env(),
        ).strip()
    except Exception:
        return ""


def _xprop_set_cardinal(xid: int, prop: str, value: int) -> bool:
    try:
        r = subprocess.run(
            ["xprop", "-id", str(xid), "-f", prop, "32c", "-set", prop, str(value)],
            env=_env(), capture_output=True, text=True, timeout=5,
        )
        if r.returncode != 0:
            log.error("xprop set %s failed: %s", prop, (r.stderr or "").strip())
        return r.returncode == 0
    except Exception as e:
        log.error("xprop set %s failed: %r", prop, e)
        return False


def _xprop_remove(xid: int, prop: str) -> bool:
    try:
        r = subprocess.run(
            ["xprop", "-id", str(xid), "-remove", prop],
            env=_env(), capture_output=True, text=True, timeout=5,
        )
        return r.returncode == 0
    except Exception:
        return False


def _geometry(xid: int) -> Tuple[int, int, int, int]:
    out = _xdotool("getwindowgeometry", str(xid))
    pos = re.search(r"Position:\s*(-?\d+),(-?\d+)", out)
    size = re.search(r"Geometry:\s*(\d+)x(\d+)", out)
    if not pos or not size:
        return (0, 0, 0, 0)
    return (int(size.group(1)), int(size.group(2)),
            int(pos.group(1)), int(pos.group(2)))


def _output_size() -> Tuple[int, int]:
    # The X root size is what gamescope uses for the overlay slot/scale, so
    # read it directly (xdotool can report a different, scaled size).
    try:
        x11, _ = _load_xlibs()
        d = _open_display()
        if d:
            try:
                root = x11.XDefaultRootWindow(d)
                a = _XWindowAttributes()
                if (x11.XGetWindowAttributes(d, root, ctypes.byref(a))
                        and a.width > 0 and a.height > 0):
                    return (a.width, a.height)
            finally:
                x11.XCloseDisplay(d)
    except Exception:
        pass
    out = _xdotool("getdisplaygeometry")
    try:
        w, h = (int(v) for v in out.split()[:2])
        return (w, h)
    except Exception:
        return (1280, 800)


def _focused_window() -> int:
    out = _xdotool("getwindowfocus").strip()
    try:
        return int(out.split()[-1], 0)
    except Exception:
        return 0


def _input_focus() -> int:
    """X input focus (cheap ctypes call; no subprocess)."""
    try:
        x11, _ = _load_xlibs()
        d = _open_display()
        if not d:
            return 0
        try:
            win = ctypes.c_ulong()
            rev = ctypes.c_int()
            x11.XGetInputFocus(d, ctypes.byref(win), ctypes.byref(rev))
            v = int(win.value)
            # None (0) / PointerRoot (1) are not real windows.
            return v if v > 1 else 0
        finally:
            x11.XCloseDisplay(d)
    except Exception:
        return 0


def list_spotify_windows(visible_only: bool = False) -> List[int]:
    args = ["search"]
    if visible_only:
        args.append("--onlyvisible")
    args += ["--class", "spotify"]
    ids: List[int] = []
    for line in _xdotool(*args).splitlines():
        line = line.strip()
        if line:
            try:
                ids.append(int(line, 0))
            except ValueError:
                pass
    return ids


def find_spotify_window() -> Optional[int]:
    """Return the main Spotify window (largest one, stable across restarts)."""
    candidates = list_spotify_windows(visible_only=True)
    if not candidates:
        candidates = list_spotify_windows(visible_only=False)
    if not candidates:
        return None

    # Keep the window we already reparented when it is still there.
    if _spotify_xid and _spotify_xid in candidates:
        return _spotify_xid
    if _xid and _xid in candidates:
        return _xid

    best: Optional[int] = None
    best_area = 0
    for xid in candidates:
        w, h, _, _ = _geometry(xid)
        area = w * h
        if area > best_area:
            best, best_area = xid, area
    if best is not None and best_area >= 200 * 200:
        return best
    return candidates[0] if candidates else None


# ── Atoms ──────────────────────────────────────────────────────────────────
def _is_marked(xid: int) -> bool:
    """True if the window still carries one of our gamescope atoms set to 1.

    `xprop` answers "no such atom on any window." (Desktop Mode: gamescope
    never created the atom) or "not found" — neither is a set property, and
    treating them as set left the QAM button on "Collapse" while nothing was
    displayed.
    """
    for atom in (ATOM_EXTERNAL, ATOM_OVERLAY):
        prop = _xprop(xid, atom)
        if not prop or "no such atom" in prop or "not found" in prop:
            continue
        m = re.search(r"=\s*(\d+)", prop)
        if m and int(m.group(1)) != 0:
            return True
    return False


def _mark(xid: int) -> bool:
    """Put the host on gamescope's external-overlay plane (zpos 2).

    Always painted there: above the game / Steam library (base plane, zpos 0),
    below Steam's QAM / menu / notifications (overlay plane, zpos 3). Only one
    window is painted per plane, so the panel must not compete for zpos 3
    unless it needs input (see _grab_input).
    """
    ok = True
    ok &= _xprop_set_cardinal(xid, ATOM_EXTERNAL, 1)
    ok &= _xprop_set_cardinal(xid, ATOM_OPACITY, OVERLAY_OPACITY)
    return ok


def _grab_input(xid: int) -> bool:
    """Claim gamescope's overlay slot + input focus (pointer is on the panel).

    STEAM_OVERLAY makes gamescope raise the host in the X stack, which is what
    lets clicks reach the Spotify child. Our opacity (0xFE) is deliberately
    below an opaque Steam QAM, so Steam's UI always wins the slot back.
    """
    ok = True
    ok &= _xprop_set_cardinal(xid, ATOM_OVERLAY, 1)
    ok &= _xprop_set_cardinal(xid, ATOM_INPUT, 1)
    return ok


def _release_input(xid: int) -> None:
    """Give input focus back (game keeps keyboard; panel stays painted)."""
    _xprop_remove(xid, ATOM_INPUT)
    _xprop_remove(xid, ATOM_OVERLAY)


def _grab_x_pointer() -> int:
    """Grab the X pointer on the host, dropping native clicks.

    Returns XGrabPointer's code: 0 = we own the pointer (native clicks are
    discarded, CDP injects the click), 1 = a game already owns it (our CDP
    click is the only one Spotify can get), anything else = no bridge.
    """
    d = _host_dpy
    if not d or not _host_xid:
        return -1
    x11, _ = _load_xlibs()
    rc = x11.XGrabPointer(d, _host_xid, False, 0, 1, 1, 0, 0, 0)
    x11.XSync(d, 0)
    return int(rc)


def _ungrab_x_pointer() -> None:
    global _x_grab_rc
    d = _host_dpy
    if not d or _x_grab_rc < 0:
        _x_grab_rc = -1
        return
    x11, _ = _load_xlibs()
    x11.XUngrabPointer(d, 0)
    x11.XSync(d, 0)
    _x_grab_rc = -1


def _unmark(xid: int) -> None:
    for prop in (ATOM_INPUT, ATOM_OVERLAY, ATOM_EXTERNAL, ATOM_OPACITY,
                 ATOM_HOST):
        _xprop_remove(xid, prop)


def is_overlay_active() -> bool:
    # Logical state first: while the QAM is open we temporarily remove the
    # gamescope atoms, but the overlay is still "open" for the UI.
    if _shown:
        return True
    xid = _xid or find_spotify_window()
    if not xid:
        return False
    if _is_marked(xid):
        return True
    other = find_spotify_window()
    return bool(other and other != xid and _is_marked(other))


# ── X11 window plumbing (host window + shape) ──────────────────────────────
class _XRect(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_short),
        ("y", ctypes.c_short),
        ("w", ctypes.c_ushort),
        ("h", ctypes.c_ushort),
    ]


class _XSetWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("background_pixmap", ctypes.c_ulong),
        ("background_pixel", ctypes.c_ulong),
        ("border_pixmap", ctypes.c_ulong),
        ("border_pixel", ctypes.c_ulong),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("cursor", ctypes.c_ulong),
    ]


class _XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong),
        ("c_class", ctypes.c_int),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("screen", ctypes.c_void_p),
    ]


class _XSizeHints(ctypes.Structure):
    _fields_ = [
        ("flags", ctypes.c_long),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("min_width", ctypes.c_int),
        ("min_height", ctypes.c_int),
        ("max_width", ctypes.c_int),
        ("max_height", ctypes.c_int),
        ("width_inc", ctypes.c_int),
        ("height_inc", ctypes.c_int),
        ("min_aspect_x", ctypes.c_int),
        ("min_aspect_y", ctypes.c_int),
        ("max_aspect_x", ctypes.c_int),
        ("max_aspect_y", ctypes.c_int),
        ("base_width", ctypes.c_int),
        ("base_height", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
    ]


_xlibs = None
_xlibs_lock = threading.Lock()
_xenv_lock = threading.Lock()


class _XVisualInfo(ctypes.Structure):
    _fields_ = [
        ("visual", ctypes.c_void_p),
        ("visualid", ctypes.c_ulong),
        ("screen", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("class_", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
        ("colormap_size", ctypes.c_int),
        ("bits_per_rgb", ctypes.c_int),
    ]

CW_BACK_PIXEL = 1 << 1
CW_BORDER_PIXEL = 1 << 3
CW_OVERRIDE_REDIRECT = 1 << 9
CW_COLORMAP = 1 << 13
TRUE_COLOR = 4
ALLOC_NONE = 0
INPUT_OUTPUT = 1
MAP_VIEWABLE = 2
REVERT_TO_PARENT = 2
RETAIN_PERMANENT = 2
PMIN_SIZE = 1 << 4
PMAX_SIZE = 1 << 5

# Xlib's default handler exits the process on any BadMatch (e.g. focusing a
# window that is not viewable yet). The backend must survive those.
_X_ERROR_FUNC = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


def _x_ignore_error(dpy, event):
    return 0


_x_error_cb = _X_ERROR_FUNC(_x_ignore_error)


def _load_xlibs():
    global _xlibs
    with _xlibs_lock:
        if _xlibs is not None:
            return _xlibs
        x11 = ctypes.CDLL("libX11.so.6")
        x11.XSetErrorHandler.argtypes = [_X_ERROR_FUNC]
        x11.XSetErrorHandler.restype = ctypes.c_void_p
        x11.XSetErrorHandler(_x_error_cb)
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XFlush.argtypes = [ctypes.c_void_p]
        x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XGrabPointer.restype = ctypes.c_int
        x11.XGrabPointer.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_uint,
            ctypes.c_int, ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        x11.XUngrabPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XInternAtom.restype = ctypes.c_ulong
        x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        x11.XChangeProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
        ]
        x11.XDefaultRootWindow.restype = ctypes.c_ulong
        x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x11.XCreateSimpleWindow.restype = ctypes.c_ulong
        x11.XCreateSimpleWindow.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
            ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        x11.XDefaultScreen.restype = ctypes.c_int
        x11.XDefaultScreen.argtypes = [ctypes.c_void_p]
        x11.XMatchVisualInfo.restype = ctypes.c_int
        x11.XMatchVisualInfo.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(_XVisualInfo),
        ]
        x11.XCreateColormap.restype = ctypes.c_ulong
        x11.XCreateColormap.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_int,
        ]
        x11.XFreeColormap.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XCreateWindow.restype = ctypes.c_ulong
        x11.XCreateWindow.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
            ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_int,
            ctypes.c_uint, ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(_XSetWindowAttributes),
        ]
        x11.XChangeWindowAttributes.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.POINTER(_XSetWindowAttributes),
        ]
        x11.XDestroyWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XMapWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XUnmapWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XRaiseWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x11.XReparentWindow.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_int, ctypes.c_int,
        ]
        x11.XResizeWindow.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_uint, ctypes.c_uint,
        ]
        x11.XMoveWindow.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
        ]
        x11.XClearArea.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
            ctypes.c_uint, ctypes.c_uint, ctypes.c_int,
        ]
        x11.XSetInputFocus.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong,
        ]
        x11.XGetInputFocus.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int),
        ]
        x11.XQueryPointer.restype = ctypes.c_int
        x11.XQueryPointer.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_uint),
        ]
        x11.XSetWMNormalHints.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XSizeHints),
        ]
        x11.XSetCloseDownMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XGetWindowAttributes.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(_XWindowAttributes),
        ]
        x11.XQueryTree.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
            ctypes.POINTER(ctypes.c_uint),
        ]
        x11.XGetGeometry.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint),
        ]
        x11.XGetWindowProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_long, ctypes.c_long, ctypes.c_int, ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
        ]
        x11.XFree.argtypes = [ctypes.c_void_p]
        xext = ctypes.CDLL("libXext.so.6")
        xext.XShapeCombineRectangles.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.POINTER(_XRect), ctypes.c_int, ctypes.c_int,
            ctypes.c_int,
        ]
        xext.XShapeCombineMask.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_ulong, ctypes.c_int,
        ]
        _xlibs = (x11, xext)
        return _xlibs


def _open_display():
    """Open the active X display with the resolved DISPLAY/XAUTHORITY."""
    x11, _ = _load_xlibs()
    env = _env()
    with _xenv_lock:
        old_d = os.environ.get("DISPLAY")
        old_a = os.environ.get("XAUTHORITY")
        os.environ["DISPLAY"] = env.get("DISPLAY") or ":0"
        if env.get("XAUTHORITY"):
            os.environ["XAUTHORITY"] = env["XAUTHORITY"]
        else:
            os.environ.pop("XAUTHORITY", None)
        try:
            return x11.XOpenDisplay(None)
        finally:
            if old_d is None:
                os.environ.pop("DISPLAY", None)
            else:
                os.environ["DISPLAY"] = old_d
            if old_a is None:
                os.environ.pop("XAUTHORITY", None)
            else:
                os.environ["XAUTHORITY"] = old_a


def _parent_of(d, xid: int) -> int:
    x11, _ = _load_xlibs()
    rr = ctypes.c_ulong()
    pr = ctypes.c_ulong()
    ch = ctypes.POINTER(ctypes.c_ulong)()
    n = ctypes.c_uint()
    if not x11.XQueryTree(d, xid, ctypes.byref(rr), ctypes.byref(pr),
                          ctypes.byref(ch), ctypes.byref(n)):
        return 0
    if ch:
        x11.XFree(ch)
    return int(pr.value)


def _children_of(d, xid: int) -> List[int]:
    x11, _ = _load_xlibs()
    rr = ctypes.c_ulong()
    pr = ctypes.c_ulong()
    ch = ctypes.POINTER(ctypes.c_ulong)()
    n = ctypes.c_uint()
    if not x11.XQueryTree(d, xid, ctypes.byref(rr), ctypes.byref(pr),
                          ctypes.byref(ch), ctypes.byref(n)):
        return []
    out: List[int] = []
    try:
        for i in range(n.value):
            out.append(int(ch[i]))
    finally:
        if ch:
            x11.XFree(ch)
    return out


def _is_viewable(d, xid: int) -> bool:
    x11, _ = _load_xlibs()
    a = _XWindowAttributes()
    if not x11.XGetWindowAttributes(d, xid, ctypes.byref(a)):
        return False
    return a.map_state == MAP_VIEWABLE


def _shape_round_rect(d, xid: int, ox: int, oy: int, w: int, h: int,
                      radius: int = CORNER_RADIUS) -> bool:
    """Clip a window to a rounded rectangle placed at (ox, oy)."""
    if w <= 0 or h <= 0:
        return False
    try:
        x11, xext = _load_xlibs()
        r = max(0, min(radius, w // 2, h // 2))
        rows = []
        for y in range(h):
            if y < r:
                dy = r - y
            elif y >= h - r:
                dy = y - (h - r) + 1
            else:
                dy = 0
            inset = 0
            if dy:
                inset = int(round(r - math.sqrt(max(0.0, r * r - dy * dy))))
            rows.append(_XRect(ox + inset, oy + y, max(1, w - 2 * inset), 1))
        arr = (_XRect * len(rows))(*rows)
        # ShapeBounding = 0, ShapeSet = 0, Unsorted = 0
        xext.XShapeCombineRectangles(d, xid, 0, 0, 0, arr, len(rows), 0, 0)
        x11.XFlush(d)
        return True
    except Exception as e:
        log.warning("rounded shape failed: %r", e)
        return False


def _set_rounded_shape(xid: int, w: int, h: int, radius: int = CORNER_RADIUS) -> bool:
    d = _open_display()
    if not d:
        return False
    try:
        return _shape_round_rect(d, xid, 0, 0, w, h, radius)
    finally:
        x11, _ = _load_xlibs()
        x11.XCloseDisplay(d)


def _clear_shape(xid: int) -> bool:
    try:
        x11, xext = _load_xlibs()
        d = _open_display()
        if not d:
            return False
        xext.XShapeCombineMask(d, xid, 0, 0, 0, 0, 0)  # None + ShapeSet
        x11.XFlush(d)
        x11.XCloseDisplay(d)
        return True
    except Exception:
        return False


# ── Host window lifecycle ──────────────────────────────────────────────────
def _host_display():
    """Persistent X connection that owns the host window."""
    global _host_dpy
    if _host_dpy:
        return _host_dpy
    d = _open_display()
    if not d:
        return None
    x11, _ = _load_xlibs()
    # If this process dies, a normal X disconnect would destroy the host AND
    # its Spotify child. Retain the resources instead; the next cleanup pass
    # destroys the (childless) host explicitly.
    x11.XSetCloseDownMode(d, RETAIN_PERMANENT)
    _host_dpy = d
    return d


def _argb_visual(d):
    """(visual, colormap) of a 32-bit ARGB visual, or (None, 0)."""
    x11, _ = _load_xlibs()
    root = x11.XDefaultRootWindow(d)
    vi = _XVisualInfo()
    if not x11.XMatchVisualInfo(d, x11.XDefaultScreen(d), 32, TRUE_COLOR,
                                ctypes.byref(vi)):
        return None, 0
    cmap = x11.XCreateColormap(d, root, vi.visual, ALLOC_NONE)
    if not cmap:
        return None, 0
    return vi.visual, cmap


def _create_host(d, out_w: int, out_h: int, panel_w: int, panel_h: int,
                 panel_x: int, panel_y: int) -> int:
    """Fullscreen override-redirect ARGB host with the dim painted in it.

    gamescope ignores XShape entirely (the area outside the shape keeps
    undefined *opaque* pixels), so the margins must be real transparent
    pixels: a 32-bit ARGB window filled with 45% black. gamescope composites
    that with per-pixel alpha, which dims the game and lets it show through
    around the panel.
    """
    global _host_cmap
    x11, _ = _load_xlibs()
    root = x11.XDefaultRootWindow(d)
    attrs = _XSetWindowAttributes()
    attrs.override_redirect = 1
    attrs.background_pixel = HOST_DIM_PIXEL
    attrs.border_pixel = 0
    host = 0
    visual, cmap = _argb_visual(d)
    if visual:
        attrs.colormap = cmap
        host = x11.XCreateWindow(
            d, root, 0, 0, out_w, out_h, 0, 32, INPUT_OUTPUT, visual,
            CW_OVERRIDE_REDIRECT | CW_COLORMAP | CW_BACK_PIXEL
            | CW_BORDER_PIXEL, ctypes.byref(attrs),
        )
        if host:
            _host_cmap = cmap
        else:
            x11.XFreeColormap(d, cmap)
    if not host:
        # No ARGB visual: fall back to an opaque black host (no see-through).
        host = x11.XCreateSimpleWindow(d, root, 0, 0, out_w, out_h, 0, 0, 0)
        if not host:
            return 0
        attrs = _XSetWindowAttributes()
        attrs.override_redirect = 1
        x11.XChangeWindowAttributes(d, host, CW_OVERRIDE_REDIRECT,
                                    ctypes.byref(attrs))
    # Fixed min=max hints. Without them gamescope mistakes this
    # override-redirect window with a single child for an old SDL fullscreen
    # window: it would move the child to 0,0 and shrink the host to it.
    hints = _XSizeHints()
    hints.flags = PMIN_SIZE | PMAX_SIZE
    hints.min_width = hints.max_width = out_w
    hints.min_height = hints.max_height = out_h
    x11.XSetWMNormalHints(d, host, ctypes.byref(hints))
    x11.XSync(d, 0)
    return host


def _evacuate_children(d, host: int) -> None:
    """Reparent any leftover child to root before destroying its host."""
    x11, _ = _load_xlibs()
    root = x11.XDefaultRootWindow(d)
    a = _XWindowAttributes()
    rw = rh = 0
    if x11.XGetWindowAttributes(d, root, ctypes.byref(a)):
        rw, rh = a.width, a.height
    for child in _children_of(d, host):
        x11.XReparentWindow(d, child, root, 0, 0)
        if rw > 0 and rh > 0:
            x11.XResizeWindow(d, child, rw, rh)
        x11.XMoveWindow(d, child, 0, 0)
        _clear_shape(child)
        x11.XMapWindow(d, child)
        x11.XRaiseWindow(d, child)
    x11.XSync(d, 0)


def _destroy_host() -> None:
    global _host_xid, _host_dpy, _xid, _host_cmap
    d = _host_dpy
    host = _host_xid
    if d and host:
        x11, _ = _load_xlibs()
        _evacuate_children(d, host)
        x11.XDestroyWindow(d, host)
        if _host_cmap:
            x11.XFreeColormap(d, _host_cmap)
            _host_cmap = 0
        x11.XSync(d, 0)
        _host_xid = None
        _xid = None
    if d:
        x11, _ = _load_xlibs()
        x11.XCloseDisplay(d)
        _host_dpy = None
    try:
        HOST_FILE.unlink()
    except FileNotFoundError:
        pass


def _write_host_file(host: int) -> None:
    try:
        HOST_FILE.write_text(json.dumps({
            "display": _env().get("DISPLAY") or ":0",
            "xid": int(host),
            "token": int(_host_token),
        }))
    except Exception:
        pass


def _cleanup_stale_host() -> None:
    """Destroy a host left behind by a previous (crashed) backend process."""
    try:
        data = json.loads(HOST_FILE.read_text())
        host = int(data["xid"])
        display = data.get("display")
        token = int(data.get("token") or 0)
    except Exception:
        return
    if display != (_env().get("DISPLAY") or ":0"):
        # Different X server: the retained window does not exist any more.
        try:
            HOST_FILE.unlink()
        except FileNotFoundError:
            pass
        return
    d = _open_display()
    if not d:
        return
    try:
        x11, _ = _load_xlibs()
        a = _XWindowAttributes()
        if x11.XGetWindowAttributes(d, host, ctypes.byref(a)):
            # Never touch a window that merely reused the same id (X server
            # restarted since): our random marker must still be there.
            a_tok = x11.XInternAtom(d, ATOM_HOST.encode(), False)
            if token and _cardinal(d, x11, host, a_tok) == token:
                log.info("cleaning stale host xid=%s", host)
                _evacuate_children(d, host)
                x11.XDestroyWindow(d, host)
                x11.XSync(d, 0)
    finally:
        x11, _ = _load_xlibs()
        x11.XCloseDisplay(d)
    try:
        HOST_FILE.unlink()
    except FileNotFoundError:
        pass


def _reparent_to_root(d, spotify: int) -> None:
    x11, _ = _load_xlibs()
    root = x11.XDefaultRootWindow(d)
    w, h, x, y = _saved_geom or (0, 0, 0, 0)
    x11.XReparentWindow(d, spotify, root, x, y)
    if w > 0 and h > 0:
        x11.XResizeWindow(d, spotify, w, h)
    x11.XMoveWindow(d, spotify, x, y)
    x11.XMapWindow(d, spotify)
    x11.XRaiseWindow(d, spotify)
    x11.XSync(d, 0)


# ── Dim layer ──────────────────────────────────────────────────────────────
def _read_dim_pid() -> Optional[int]:
    try:
        pid = int(DIM_PID_FILE.read_text().strip())
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        if any(b"dim_overlay.py" in c for c in cmd):
            return pid
    except Exception:
        pass
    return None


def _start_dim(w: int, h: int) -> None:
    # The dim is now painted by the host window itself (45% black per-pixel
    # ARGB alpha). A separate fullscreen dim window cannot work: gamescope
    # ignores XShape, so the host would be an opaque rectangle above it.
    log.info("dim layer: painted by the host (no separate window)")
    return


def _stop_dim() -> None:
    pid = _read_dim_pid()
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        for _ in range(20):
            if not Path(f"/proc/{pid}").exists():
                break
            time.sleep(0.05)
        else:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        log.info("dim layer stopped pid=%s", pid)
    try:
        DIM_PID_FILE.unlink()
    except FileNotFoundError:
        pass
    try:
        DIM_XID_FILE.unlink()
    except FileNotFoundError:
        pass


def _dim_window() -> int:
    try:
        return int(DIM_XID_FILE.read_text().strip())
    except Exception:
        return 0


def _set_dim_visible(visible: bool) -> None:
    """Map/unmap the dim layer (keeps its process alive)."""
    xid = _dim_window()
    if not xid:
        return
    d = _open_display()
    if not d:
        return
    try:
        x11, _ = _load_xlibs()
        if visible:
            x11.XMapWindow(d, xid)
        else:
            x11.XUnmapWindow(d, xid)
        x11.XSync(d, 0)
    except Exception as e:
        log.debug("dim map/unmap failed: %r", e)
    finally:
        x11, _ = _load_xlibs()
        x11.XCloseDisplay(d)


# ── Watcher: B button, Steam overlay detection, geometry guard ─────────────
def _evdev_name(fd: int) -> str:
    try:
        import fcntl
        buf = ctypes.create_string_buffer(256)
        fcntl.ioctl(fd, 0x81004506, buf)  # EVIOCGNAME(256)
        return buf.value.decode(errors="replace")
    except Exception:
        return ""


def _load_xwin():
    return _load_xlibs()[0]


def _cardinal(d, x11, xid: int, atom: int):
    actual_type = ctypes.c_ulong()
    actual_format = ctypes.c_int()
    nitems = ctypes.c_ulong()
    after = ctypes.c_ulong()
    prop = ctypes.POINTER(ctypes.c_ubyte)()
    st = x11.XGetWindowProperty(
        d, xid, atom, 0, 1, 0, 6,  # XA_CARDINAL
        ctypes.byref(actual_type), ctypes.byref(actual_format),
        ctypes.byref(nitems), ctypes.byref(after), ctypes.byref(prop),
    )
    if st != 0 or not prop or nitems.value < 1:
        return None
    try:
        # Format-32 items come back as C longs and Xlib sign-extends them;
        # mask so an opacity of 0xFEFFFFFF stays 0xFEFFFFFF.
        return int(ctypes.cast(prop, ctypes.POINTER(ctypes.c_ulong))[0]) & 0xFFFFFFFF
    finally:
        x11.XFree(prop)


def _steam_overlay_open(self_xid: int, root_w: int) -> bool:
    """True when Steam's own overlay (QAM, OSK, Steam menu) is visible."""
    x11 = _load_xwin()
    d = _open_display()
    if not d:
        return False
    try:
        root = x11.XDefaultRootWindow(d)
        a_overlay = x11.XInternAtom(d, ATOM_OVERLAY.encode(), False)
        a_input = x11.XInternAtom(d, ATOM_INPUT.encode(), False)
        a_opacity = x11.XInternAtom(d, ATOM_OPACITY.encode(), False)

        def check(w: int) -> bool:
            if w == self_xid:
                return False
            if _cardinal(d, x11, w, a_overlay) != 1:
                return False
            if not _is_viewable(d, w):
                return False
            takes_input = _cardinal(d, x11, w, a_input) == 1
            op = _cardinal(d, x11, w, a_opacity)
            if op is None:
                op = 0xFFFFFFFF
            # An overlay that grabs input (QAM, OSK) always wins, even when
            # Steam does not publish an opacity for it.
            if not takes_input and op < STEAM_OVERLAY_OPEN_OPACITY:
                return False
            gr = ctypes.c_ulong()
            gx = ctypes.c_int()
            gy = ctypes.c_int()
            gw = ctypes.c_uint()
            gh = ctypes.c_uint()
            gb = ctypes.c_uint()
            gd = ctypes.c_uint()
            if not x11.XGetGeometry(d, w, ctypes.byref(gr), ctypes.byref(gx),
                                    ctypes.byref(gy), ctypes.byref(gw),
                                    ctypes.byref(gh), ctypes.byref(gb),
                                    ctypes.byref(gd)):
                return False
            # The QAM can be a narrow side panel: it also asks for input.
            return (gw.value >= root_w * STEAM_OVERLAY_MIN_WIDTH_RATIO
                    or takes_input)

        top = _children_of(d, root)
        for w in top:
            if check(w):
                return True
        # Some Steam versions nest the QAM one level down. Cap the scan so a
        # huge CEF child list cannot stall the 200 ms watcher tick.
        budget = 300
        for w in top:
            if w == self_xid or budget <= 0:
                continue
            for child in _children_of(d, w):
                budget -= 1
                if check(child):
                    return True
                if budget <= 0:
                    break
        return False
    finally:
        x11.XCloseDisplay(d)


def _focused_app() -> int:
    """GAMESCOPE_FOCUSED_APP_GFX (root property, Gaming Mode only)."""
    x11 = _load_xwin()
    d = _open_display()
    if not d:
        return 0
    try:
        root = x11.XDefaultRootWindow(d)
        a = x11.XInternAtom(d, b"GAMESCOPE_FOCUSED_APP_GFX", False)
        v = _cardinal(d, x11, root, a)
        return int(v or 0)
    finally:
        x11.XCloseDisplay(d)


def _games_running() -> int:
    """STEAM_GAMES_RUNNING root property (number of running games)."""
    x11 = _load_xwin()
    d = _open_display()
    if not d:
        return 0
    try:
        root = x11.XDefaultRootWindow(d)
        a = x11.XInternAtom(d, b"STEAM_GAMES_RUNNING", False)
        return int(_cardinal(d, x11, root, a) or 0)
    except Exception:
        return 0
    finally:
        x11.XCloseDisplay(d)


def _input_app() -> int:
    """GAMESCOPE_FOCUSED_APP (appID of gamescope's input focus window).

    Our own host reports 0 here; Steam's UI reports 769 when the QAM or the
    Steam menu grabs input.
    """
    x11 = _load_xwin()
    d = _open_display()
    if not d:
        return 0
    try:
        root = x11.XDefaultRootWindow(d)
        a = x11.XInternAtom(d, b"GAMESCOPE_FOCUSED_APP", False)
        return int(_cardinal(d, x11, root, a) or 0)
    except Exception:
        return 0
    finally:
        x11.XCloseDisplay(d)


def _pointer_root() -> Optional[Tuple[int, int, bool]]:
    """(host_x, host_y, inside_panel) straight from the X server.

    Host coordinates, not the X child under the pointer: when the game is
    above the host the child is the game, yet hovering the panel must still
    start the grab. The host is fullscreen at (0,0), so these are also root
    coordinates in practice.
    """
    d = _host_dpy
    if not d or not _host_xid:
        return None
    pw, ph, px, py = _target_geom
    x11, _ = _load_xlibs()
    root = x11.XDefaultRootWindow(d)
    rr = ctypes.c_ulong()
    child = ctypes.c_ulong()
    rx = ctypes.c_int(); ry = ctypes.c_int()
    wx = ctypes.c_int(); wy = ctypes.c_int()
    mask = ctypes.c_uint()
    if not x11.XQueryPointer(d, root, ctypes.byref(rr), ctypes.byref(child),
                             ctypes.byref(rx), ctypes.byref(ry),
                             ctypes.byref(wx), ctypes.byref(wy),
                             ctypes.byref(mask)):
        return None
    hw, hh, hx, hy, _ = _win_geom(d, _host_xid)
    x0 = hx + px
    y0 = hy + py
    inside = (pw > 0 and ph > 0
              and x0 <= rx.value < x0 + pw
              and y0 <= ry.value < y0 + ph)
    return int(rx.value - hx), int(ry.value - hy), bool(inside)


def _pointer_in_panel() -> bool:
    pos = _pointer_root()
    return bool(pos and pos[2])


def _yield_panel(reason: str) -> None:
    """Hide the panel while Steam's UI owns the screen.

    On the library the QAM/menu is drawn by the same fullscreen window as the
    library itself, so nothing can be painted above it. Instead of moving or
    unmapping the host (which made Spotify/CEF stop repainting and the panel
    come back blank or half-drawn), only its opacity is set to 0: the host
    stays on screen and mapped, Spotify keeps rendering, gamescope just stops
    compositing it. Restoring the opacity reveals the live window instantly.
    """
    global _yielded, _input_grabbed
    if _yielded or not _host_xid:
        return
    _yielded = True
    _xprop_set_cardinal(_host_xid, ATOM_OPACITY, 0)
    # Steam's UI must own the input while it is up.
    if _input_grabbed:
        _release_input(_host_xid)
        _input_grabbed = False
        _ungrab_x_pointer()
    log.info("panel hidden (%s)", reason)


def _restore_panel() -> None:
    global _yielded
    if not _yielded or not _host_xid:
        return
    _yielded = False
    _xprop_set_cardinal(_host_xid, ATOM_OPACITY, OVERLAY_OPACITY)
    # gamescope may have skipped this layer while it was fully transparent;
    # nudge CEF with an Expose so the first visible frame is complete.
    d = _host_dpy
    if d and _spotify_xid:
        try:
            x11, _ = _load_xlibs()
            x11.XClearArea(d, _spotify_xid, 0, 0, 0, 0, 1)
            x11.XRaiseWindow(d, _spotify_xid)
            x11.XSync(d, 0)
        except Exception as e:
            log.debug("restore repaint failed: %r", e)
    log.info("panel restored")


def _refocus_spotify() -> None:
    d = _host_dpy
    if not d or not _spotify_xid:
        return
    x11, _ = _load_xlibs()
    x11.XSetInputFocus(d, _spotify_xid, REVERT_TO_PARENT, 0)
    x11.XSync(d, 0)


def _base_window() -> int:
    """Top-level viewable window of the game app running under the panel."""
    d = _host_dpy
    if not d or not _game_app:
        return 0
    x11, _ = _load_xlibs()
    root = x11.XDefaultRootWindow(d)
    a_game = x11.XInternAtom(d, "STEAM_GAME".encode(), False)
    for w in _children_of(d, root):
        if w in (_host_xid, _spotify_xid):
            continue
        try:
            if (_is_viewable(d, w)
                    and _cardinal(d, x11, w, a_game) == _game_app):
                return w
        except Exception:
            continue
    return 0


def _restore_game_focus() -> None:
    """Give the keyboard back to the game when the pointer leaves the panel."""
    base = _base_window()
    if not base:
        return
    d = _host_dpy
    x11, _ = _load_xlibs()
    x11.XSetInputFocus(d, base, REVERT_TO_PARENT, 0)
    x11.XSync(d, 0)


def _pin_geometry() -> None:
    """Keep the Spotify child at the panel rectangle inside the host."""
    if not _host_xid or not _spotify_xid:
        return
    d = _host_dpy
    if not d:
        return
    w, h, x, y = _target_geom
    if w <= 0 or h <= 0:
        return
    x11, _ = _load_xlibs()
    if _parent_of(d, _spotify_xid) != _host_xid:
        log.info("Spotify left the host -> re-adopted")
        x11.XReparentWindow(d, _spotify_xid, _host_xid, x, y)
        x11.XResizeWindow(d, _spotify_xid, w, h)
        _shape_round_rect(d, _spotify_xid, 0, 0, w, h)
        x11.XMapWindow(d, _spotify_xid)
        x11.XSync(d, 0)
        return
    cw, ch, cx, cy = _geometry(_spotify_xid)
    if (cw, ch) != (w, h) or abs(cx - x) > 1 or abs(cy - y) > 1:
        log.info("geometry drifted (%s,%s %sx%s) -> pinned", cx, cy, cw, ch)
        x11.XResizeWindow(d, _spotify_xid, w, h)
        x11.XMoveWindow(d, _spotify_xid, x, y)
        x11.XSync(d, 0)
    # Re-apply every tick: Spotify/GTK resets its shape on resize or redraw,
    # and gamescope only shows the corners when the shape is set when the
    # parent pixmap is composited.
    _shape_round_rect(d, _spotify_xid, 0, 0, w, h)


def _win_geom(d, xid: int) -> Tuple[int, int, int, int, bool]:
    """(w, h, x, y, viewable) straight from the server, no subprocess."""
    try:
        x11, _ = _load_xlibs()
        a = _XWindowAttributes()
        if not x11.XGetWindowAttributes(d, xid, ctypes.byref(a)):
            return (0, 0, 0, 0, False)
        return (a.width, a.height, a.x, a.y, a.map_state == MAP_VIEWABLE)
    except Exception:
        return (0, 0, 0, 0, False)


def _diag_stack(tag: str) -> None:
    """Log the X stack and gamescope focus properties (temporary diagnosis)."""
    d = _host_dpy
    if not d:
        return
    x11, _ = _load_xlibs()
    root = x11.XDefaultRootWindow(d)
    a_overlay = x11.XInternAtom(d, ATOM_OVERLAY.encode(), False)
    a_input = x11.XInternAtom(d, ATOM_INPUT.encode(), False)
    a_opacity = x11.XInternAtom(d, ATOM_OPACITY.encode(), False)
    a_game = x11.XInternAtom(d, b"STEAM_GAME", False)
    a_fwin = x11.XInternAtom(d, b"GAMESCOPE_FOCUSED_WINDOW", False)
    a_fapp = x11.XInternAtom(d, b"GAMESCOPE_FOCUSED_APP", False)
    a_fgfx = x11.XInternAtom(d, b"GAMESCOPE_FOCUSED_APP_GFX", False)
    parts = []
    for w in _children_of(d, root):
        try:
            attrs = _XWindowAttributes()
            if not x11.XGetWindowAttributes(d, w, ctypes.byref(attrs)):
                continue
            parts.append(
                "0x%x%s %dx%d@%d,%d ov=%s in=%s op=%s game=%s" % (
                    w, "*" if attrs.map_state == MAP_VIEWABLE else "",
                    attrs.width, attrs.height, attrs.x, attrs.y,
                    _cardinal(d, x11, w, a_overlay),
                    _cardinal(d, x11, w, a_input),
                    _cardinal(d, x11, w, a_opacity),
                    _cardinal(d, x11, w, a_game),
                )
            )
            # One level down: the QAM may be a child of Steam's UI window.
            budget = 40
            for c in _children_of(d, w):
                if budget <= 0:
                    break
                budget -= 1
                ca = _XWindowAttributes()
                if not x11.XGetWindowAttributes(d, c, ctypes.byref(ca)):
                    continue
                if not (_cardinal(d, x11, c, a_overlay)
                        or _cardinal(d, x11, c, a_input)):
                    continue
                parts.append(
                    "  child 0x%x%s %dx%d@%d,%d ov=%s in=%s op=%s game=%s" % (
                        c, "*" if ca.map_state == MAP_VIEWABLE else "",
                        ca.width, ca.height, ca.x, ca.y,
                        _cardinal(d, x11, c, a_overlay),
                        _cardinal(d, x11, c, a_input),
                        _cardinal(d, x11, c, a_opacity),
                        _cardinal(d, x11, c, a_game),
                    )
                )
        except Exception:
            continue
    child = ""
    if _spotify_xid:
        sw, sh, sx, sy, sview = _win_geom(d, _spotify_xid)
        child = " child=0x%x %dx%d@%d,%d%s parent=0x%x" % (
            _spotify_xid, sw, sh, sx, sy,
            "" if sview else " (hidden)", _parent_of(d, _spotify_xid) or 0)
    log.info(
        "stack[%s] fwin=0x%x app=%s gfx=%s host=0x%x grabbed=%s xgrab=%s "
        "yielded=%s ingame=%s qam=%s view=%s%s: %s",
        tag,
        int(_cardinal(d, x11, root, a_fwin) or 0),
        _cardinal(d, x11, root, a_fapp),
        _cardinal(d, x11, root, a_fgfx),
        _host_xid or 0, _input_grabbed, _x_grab_rc, _yielded, _in_game,
        _steam_qam, _cdp_view, child,
        " | ".join(parts),
    )


def _tick(check_geometry: bool = False) -> None:
    """Keep geometry pinned, and on the library hand input focus over on hover.

    Painting always stays on the external-overlay plane (zpos 2): above the
    game and above the library, below Steam's in-game QAM / Steam menu
    (overlay plane, zpos 3). In game we never take the overlay slot, so
    Steam's UI keeps both the input focus and the top plane; Spotify still
    receives real clicks because they are injected through CDP. On the
    library Steam's UI is not an overlay, so hovering can safely raise the
    host and let the pointer act on Spotify natively.
    """
    global _game_app, _input_grabbed, _last_diag, _in_game, _library_since
    global _x_grab_rc, _cdp_view, _cdp_view_at
    if not _shown or not _xid:
        return
    was_in_game = _in_game
    try:
        app = _focused_app()
        now = time.time()
        if app and app != STEAM_APP_ID:
            _library_since = 0.0
            if app != _game_app:
                _game_app = app
                log.info("base app under the panel: %s", app)
            _in_game = True
        else:
            # The library reports Steam (769) or nothing. Wait a moment before
            # leaving game mode: GAMESCOPE_FOCUSED_APP_GFX can read 0/769 for
            # an instant while a game loads or redraws.
            if not _library_since:
                _library_since = now
            elif now - _library_since >= 0.6:
                _game_app = 0
                _in_game = False
    except Exception:
        pass

    try:
        if _in_game != was_in_game:
            log.info("panel now over the %s", "game" if _in_game else "library")
            if _input_grabbed and _in_game:
                _release_input(_host_xid)
                _input_grabbed = False
                _ungrab_x_pointer()
            if _yielded:
                _restore_panel()

        over = _pointer_in_panel() and not _yielded
        # In-game: never take the overlay slot. Steam's in-game overlay window
        # is gamescope's input focus and lives on the overlay plane (zpos 3);
        # taking the slot would push the QAM/Steam menu behind our panel and
        # steal input from the game. Spotify still gets clicks, injected
        # through CDP, which needs neither gamescope focus nor X pointer
        # events. On the library the Steam UI is not an overlay, so hovering
        # can safely take the slot and give Spotify the real pointer.
        want = over and not _in_game
        if want and not _input_grabbed:
            if _grab_input(_host_xid):
                _input_grabbed = True
                _x_grab_rc = _grab_x_pointer()
                log.info("input: panel grabbed (xgrab=%s)", _x_grab_rc)
        elif not want and _input_grabbed:
            _release_input(_host_xid)
            _input_grabbed = False
            _ungrab_x_pointer()
            log.info("input: released to game")
            try:
                _restore_game_focus()
            except Exception:
                pass
        if _input_grabbed and _x_grab_rc != 0:
            # A game may still own the grab, or the host may have been mapped
            # only after the first attempt: retry until native clicks are
            # suppressed (otherwise a click would be delivered twice).
            _x_grab_rc = _grab_x_pointer()
        # gamescope focuses the host; hand the keyboard to Spotify itself.
        if _input_grabbed:
            _refocus_spotify()

        # Spotify viewport (CSS px) for CDP click mapping; refreshed rarely.
        # Off the watcher thread: a dead CDP must never delay B.
        now = time.time()
        if now - _cdp_view_at >= 10.0:
            _cdp_view_at = now
            threading.Thread(target=_refresh_viewport, daemon=True).start()
    except Exception as e:
        log.debug("input sync failed: %r", e)

    if check_geometry:
        _pin_geometry()
        now = time.time()
        if now - _last_diag >= 15.0:
            _last_diag = now
            try:
                _diag_stack("tick")
            except Exception as e:
                log.debug("diag failed: %r", e)


def _refresh_viewport() -> None:
    global _cdp_view, _cdp_focus_emu
    try:
        if not _cdp_focus_emu:
            # The panel is never the focused window while a game runs; make
            # the page behave as if it were, so clicks and hovers are applied.
            sb._cdp_call("Emulation.setFocusEmulationEnabled",
                         {"enabled": True}, 2.0)
            _cdp_focus_emu = True
        view = sb._cdp_eval("[window.innerWidth, window.innerHeight]")
    except Exception:
        return
    if (isinstance(view, list) and len(view) == 2
            and all(isinstance(v, (int, float)) and v > 0 for v in view)):
        _cdp_view = (int(view[0]), int(view[1]))


def _panel_css_point() -> Optional[Tuple[float, float]]:
    """Pointer position mapped to Spotify's CSS viewport (or None)."""
    pos = _pointer_root()
    if not pos:
        return None
    rx, ry, inside = pos
    if not inside:
        return None
    w, h, px, py = _target_geom
    cw, ch = _cdp_view or (w, h)
    x = (rx - px) * cw / max(w, 1)
    y = (ry - py) * ch / max(h, 1)
    if not (0 <= x < cw and 0 <= y < ch):
        return None
    return x, y


def _inject_click(pressed: bool, x: float, y: float) -> None:
    try:
        sb.cdp_mouse("mouseMoved", x, y, button="none", buttons=0)
        sb.cdp_mouse("mousePressed" if pressed else "mouseReleased", x, y,
                     button="left", buttons=1 if pressed else 0,
                     click_count=1)
    except Exception as e:
        log.debug("cdp click failed: %r", e)


def _left_button(pressed: bool) -> None:
    """Real mouse/trackpad click over the panel -> CDP click into Spotify.

    Never relies on X delivery: in-game the pointer events go to Steam's
    overlay / the game, and the X grab may fail against a game's own grab.
    One physical press shows up on several nodes (evdev mouse, Deck hidraw),
    so the state is deduplicated here, not per source.
    """
    global _last_click, _left_down, _left_pt
    if not _shown:
        return
    if pressed == _left_down:
        return
    _left_down = pressed
    if _yielded:
        # Steam's UI owns the screen: its clicks are not ours.
        if pressed:
            _left_pt = None
            return
        if _left_pt is None:
            return
        pt = _left_pt
        _left_pt = None
        threading.Thread(target=_inject_click, args=(False, pt[0], pt[1]),
                         daemon=True).start()
        return
    pt = _panel_css_point()
    if pressed:
        now = time.time()
        if now - _last_click < 0.03:
            return
        _last_click = now
        if not pt:
            return
        _left_pt = pt
        threading.Thread(target=_inject_click, args=(True, pt[0], pt[1]),
                         daemon=True).start()
        return
    # Release: even if the pointer left the panel meanwhile, send it at the
    # press point so Spotify never keeps a button stuck down.
    if not pt:
        pt = _left_pt
    _left_pt = None
    if not pt:
        return
    threading.Thread(target=_inject_click, args=(False, pt[0], pt[1]),
                     daemon=True).start()


def _wheel(step: int) -> None:
    if not _shown or _yielded:
        return
    pt = _panel_css_point()
    if not pt:
        return

    def send() -> None:
        try:
            sb.cdp_mouse("mouseWheel", pt[0], pt[1], delta_y=-step * 100.0)
        except Exception:
            pass

    threading.Thread(target=send, daemon=True).start()


def _b_pressed(source: str) -> None:
    """Controller B: close Steam's QAM first, then the floating panel."""
    global _last_b, _steam_qam, _steam_btn
    now = time.time()
    if now - _last_b < 0.35:
        return
    _last_b = now
    log.info("B pressed on %s (shown=%s qam=%s)", source, _shown, _steam_qam)
    if not _shown:
        return
    if _yielded and not _in_game:
        # The panel is hidden because Steam's QAM is on screen, and this same
        # press closes that QAM: reveal the panel instead of closing it too.
        _steam_qam = False
        _steam_btn = ""
        _restore_panel()
        log.info("B pressed: QAM closed, panel revealed")
        return
    log.info("B pressed: collapsing overlay")
    hide()


def _steam_button(kind: str) -> None:
    """Steam UI button ("qam" / "steam") on the library.

    The QAM is drawn inside the library's own fullscreen window, so the panel
    is painted above it. Pressing a Steam button while the panel is up brings
    Steam's UI to the front (the panel hides); pressing the same button again
    closes that UI and the panel comes back. The first "..." press right after
    Expand only closes the QAM that is already open behind the panel.
    """
    global _steam_qam, _steam_btn, _last_steam
    now = time.time()
    if now - _last_steam < 0.2:
        return
    _last_steam = now
    if not _shown or _in_game:
        return
    if _yielded:
        if _steam_btn == kind:
            _steam_qam = False
            _steam_btn = ""
            log.info("Steam UI button (%s): closed, panel back", kind)
            _restore_panel()
        else:
            _steam_btn = kind
            log.info("Steam UI button (%s): switched, panel stays hidden", kind)
        return
    if _steam_qam and _steam_btn == kind:
        # That UI is already open behind the panel: this press closes it.
        _steam_qam = False
        _steam_btn = ""
        log.info("Steam UI button (%s): closed behind panel", kind)
        return
    # A Steam UI opens (or switches) while the panel is visible: put it on top.
    _steam_qam = True
    _steam_btn = kind
    log.info("Steam UI button (%s): open, panel hidden", kind)
    _yield_panel("Steam UI button")


def _hid_state(data: bytes) -> Optional[Tuple[bool, bool, bool, bool]]:
    """(B, left-click, QAM, Steam) of a Deck / Steam Controller report.

    Deck bits from SDL's SDL_hidapi_steamdeck.c: B = 0x20, the clickable pads
    are 0x20000 (left) / 0x40000 (right), all in ulButtonsL (low 32 bits).
    The "..." (Quick Access) button is HBUTTON_QAM = 0x40000 in ulButtonsH
    (high 32 bits); the Steam and menu buttons are ulButtonsL bits 0x2000 /
    0x4000. The trackpad click is the only mouse button Steam may keep for
    itself (it grabs the evdev mouse node), so reading it here is what makes
    the panel clickable with the Deck alone.
    """
    try:
        if len(data) >= 16 and data[0] == 0x01 and data[2] == HID_DECK_STATE:
            mask = int.from_bytes(data[8:16], "little")
            qam = bool(mask & (0x40000 << 32))
            steam = bool(mask & (0x2000 | 0x4000))
            return (bool(mask & 0x20), bool(mask & 0x00060000), qam, steam)
        if len(data) >= 6 and data[0] in HID_TRITON_STATE_REPORTS:
            mask = int.from_bytes(data[2:6], "little")
            return bool(mask & 0x02), False, False, False
    except Exception:
        pass
    return None


def _hidraw_nodes() -> List[str]:
    """Readable Valve controller hidraw nodes (Deck + Steam Controller)."""
    out = []
    try:
        for dev in sorted(Path("/sys/class/hidraw").glob("hidraw*")):
            try:
                uevent = (dev / "device" / "uevent").read_text()
            except OSError:
                continue
            m = re.search(
                r"^HID_ID=[0-9A-Fa-f]+:([0-9A-Fa-f]+):([0-9A-Fa-f]+)$",
                uevent, re.M)
            if not m:
                continue
            if int(m.group(1), 16) != HID_VENDOR_VALVE:
                continue
            product = int(m.group(2), 16)
            if product in HID_DECK_PRODUCTS or product in HID_TRITON_PRODUCTS:
                out.append(dev.name)
    except Exception:
        pass
    return out


def _watch_loop() -> None:
    fds = {}           # evdev: name -> file object
    ev_names = {}      # evdev: file object -> name (select() returns objects)
    hid = {}           # hidraw: name -> fd
    hid_names = {}     # hidraw fd -> name
    hid_prev = {}      # hidraw fd -> (last B, left-click, QAM, Steam)
    try:
        def scan(force: bool = False) -> None:
            try:
                wanted = {p.name for p in Path("/dev/input").glob("event*")}
            except Exception:
                wanted = set()
            for name in list(fds):
                if name not in wanted:
                    f = fds.pop(name)
                    ev_names.pop(f, None)
                    try:
                        f.close()
                    except Exception:
                        pass
            added = []
            for name in sorted(wanted - set(fds)):
                try:
                    f = open("/dev/input/" + name, "rb", buffering=0)
                except OSError:
                    continue
                fds[name] = f
                ev_names[f] = name
                added.append(name)

            # The Deck's built-in pad is only fed through hidraw (Steam keeps
            # it); the virtual X-Box pad evdev node only exists while a game
            # has focus, which is why B used to be invisible in the library.
            try:
                wanted_hid = set(_hidraw_nodes())
            except Exception:
                wanted_hid = set()
            for name in list(hid):
                if name not in wanted_hid:
                    fd = hid.pop(name)
                    hid_names.pop(fd, None)
                    hid_prev.pop(fd, None)
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            for name in sorted(wanted_hid - set(hid)):
                try:
                    fd = os.open("/dev/" + name, os.O_RDONLY | os.O_CLOEXEC)
                except OSError:
                    continue
                hid[name] = fd
                hid_names[fd] = name
                hid_prev[fd] = (False, False, False, False)
                added.append(name)
            if added or force:
                log.info("watcher: %d event device(s), %d hidraw%s",
                         len(fds), len(hid),
                         (" (+" + ",".join(added) + ")") if added else "")

        scan(True)
        last_scan = time.time()
        last_check = 0.0
        last_geom = 0.0
        while not _watch_stop.is_set():
            streams = list(fds.values()) + list(hid.values())
            try:
                ready, _, _ = select.select(streams, [], [], 0.15)
            except (OSError, ValueError, TypeError):
                ready = []
            for f in ready:
                name = ev_names.get(f)
                if name is not None:
                    try:
                        data = os.read(f.fileno(), 24 * 64)
                    except OSError:
                        continue
                    for off in range(0, len(data) - 23, 24):
                        _s, _u, typ, code, val = struct.unpack_from(
                            "llHHi", data, off)
                        if typ == 1 and code == BTN_EAST and val == 1:
                            _b_pressed(name)
                        elif typ == 1 and code == BTN_LEFT:
                            _left_button(val == 1)
                        elif typ == 2 and code == REL_WHEEL and val:
                            _wheel(int(val))
                else:
                    fd = f
                    try:
                        data = os.read(fd, 64)
                    except OSError:
                        continue
                    state = _hid_state(data)
                    if state is None:
                        continue
                    b, left, qam, steam = state
                    was_b, was_left, was_qam, was_steam = hid_prev.get(
                        fd, (False, False, False, False))
                    hid_prev[fd] = (b, left, qam, steam)
                    if b and not was_b:
                        _b_pressed(hid_names.get(fd, "hidraw"))
                    if qam and not was_qam:
                        _steam_button("qam")
                    if steam and not was_steam:
                        _steam_button("steam")
                    if left != was_left:
                        _left_button(left)
            now = time.time()
            if now - last_scan >= 5.0:
                last_scan = now
                try:
                    scan()
                except Exception:
                    pass
            if now - last_check >= 0.2:
                last_check = now
                check_geom = now - last_geom >= 1.0
                if check_geom:
                    last_geom = now
                _tick(check_geom)
    finally:
        for f in fds.values():
            try:
                f.close()
            except Exception:
                pass
        for fd in hid.values():
            try:
                os.close(fd)
            except OSError:
                pass


def _start_watcher() -> None:
    global _watch_thread
    if _watch_thread and _watch_thread.is_alive():
        return
    _watch_stop.clear()
    _watch_thread = threading.Thread(target=_watch_loop, name="spotideck-watch",
                                     daemon=True)
    _watch_thread.start()


def _stop_watcher() -> None:
    global _watch_thread
    _watch_stop.set()
    t = _watch_thread
    if t and t is not threading.current_thread():
        t.join(timeout=2)
    _watch_thread = None


# ── Geometry bookkeeping ───────────────────────────────────────────────────
def _save_desktop_geometry(xid: int) -> None:
    try:
        w, h, x, y = _geometry(xid)
        if w and h:
            GEOM_FILE.write_text(json.dumps({"w": w, "h": h, "x": x, "y": y}))
    except Exception:
        pass


def _restore_desktop_geometry(xid: int) -> None:
    try:
        geo = json.loads(GEOM_FILE.read_text())
        _xdotool("windowsize", str(xid), str(geo["w"]), str(geo["h"]))
        _xdotool("windowmove", str(xid), str(geo["x"]), str(geo["y"]))
    except Exception:
        pass


# ── Public API used by main.py ─────────────────────────────────────────────
def _gamescope_cmdline() -> List[str]:
    """Args of the running gamescope (to know the nested resolution)."""
    try:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                comm = (entry / "comm").read_text().strip()
            except OSError:
                continue
            if not comm.startswith("gamescope"):
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            args = [a.decode(errors="replace") for a in raw.split(b"\0") if a]
            if args:
                return args
    except Exception:
        pass
    return []


def show() -> bool:
    """Show Spotify as a floating, interactive overlay above the game."""
    global _xid, _spotify_xid, _host_xid, _shown, _target_geom
    global _root_w, _game_app, _saved_geom, _yielded, _x_grab_rc
    global _steam_qam, _steam_btn, _cdp_view, _cdp_view_at, _in_game
    global _left_down, _left_pt
    global _library_since
    with _state_lock:
        xid = find_spotify_window()
        if not xid:
            log.warning(
                "show(): no Spotify X11 window on DISPLAY=%s (XAUTHORITY=%s)",
                _env().get("DISPLAY"),
                "set" if _env().get("XAUTHORITY") else "empty",
            )
            return False

        if not _in_gaming_mode():
            # Desktop Mode: nothing to composite, just bring the window back.
            _xdotool("windowmap", str(xid))
            _xdotool("windowraise", str(xid))
            _xdotool("windowfocus", str(xid))
            _xid = None
            _spotify_xid = None
            _shown = False
            log.info("show(): desktop mode, raised xid=%s", xid)
            return True

        out_w, out_h = _output_size()
        _root_w = out_w
        panel_w = max(PANEL_MIN_WIDTH, int(round(out_w * PANEL_WIDTH_RATIO)))
        panel_h = max(PANEL_MIN_HEIGHT, int(round(out_h * PANEL_HEIGHT_RATIO)))
        panel_w = min(panel_w, out_w)
        panel_h = min(panel_h, out_h)
        panel_x = (out_w - panel_w) // 2
        panel_y = (out_h - panel_h) // 2

        if _shown and _host_xid and _spotify_xid == xid:
            _target_geom = (panel_w, panel_h, panel_x, panel_y)
            _pin_geometry()
            return True

        # Remove a host left by a crashed backend (and free any child).
        _cleanup_stale_host()

        d = _host_display()
        if not d:
            log.warning("show(): cannot open X display")
            return False
        x11, _ = _load_xlibs()

        if _saved_geom is None:
            g = _geometry(xid)
            # A leftover from a crashed backend is already at the panel size:
            # fall back to the full nested surface instead of saving that.
            if (g[0] <= 0 or g[1] <= 0
                    or (g[0] >= panel_w - 1 and g[1] >= panel_h - 1
                        and g[0] <= panel_w + 1 and g[1] <= panel_h + 1)):
                _saved_geom = (out_w, out_h, 0, 0)
            else:
                _saved_geom = g

        host = _create_host(d, out_w, out_h, panel_w, panel_h, panel_x, panel_y)
        if not host:
            log.warning("show(): cannot create host window")
            return False

        _host_xid = host
        _xid = host
        _spotify_xid = xid
        _target_geom = (panel_w, panel_h, panel_x, panel_y)

        ok = _mark(host)
        _xprop_set_cardinal(host, ATOM_HOST, _host_token)
        # The panel is opened from the QAM and must be visible at once. On the
        # library Steam draws the QAM inside the library's own fullscreen
        # window, so the panel cannot be both visible and below it: it is
        # painted above. Pressing "..." then brings the QAM back on top (the
        # panel hides), pressing it again returns to the panel.
        app = _focused_app()
        # Spotify may still think it is maximized; harmless if xdotool/EWMH
        # is not available under gamescope.
        _xdotool("windowstate", "--remove", "MAXIMIZED_VERT", str(xid))
        _xdotool("windowstate", "--remove", "MAXIMIZED_HORZ", str(xid))
        x11.XReparentWindow(d, xid, host, panel_x, panel_y)
        x11.XResizeWindow(d, xid, panel_w, panel_h)
        # Clip the Spotify child itself: the X server honours a child's shape
        # when drawing into the host's pixmap, so the corners show the dim.
        _shape_round_rect(d, xid, 0, 0, panel_w, panel_h)
        x11.XMapWindow(d, host)
        x11.XMapWindow(d, xid)
        x11.XRaiseWindow(d, xid)
        x11.XSync(d, 0)

        _write_host_file(host)
        _shown = True
        _yielded = False
        _x_grab_rc = -1
        _left_down = False
        _left_pt = None
        _cdp_view = None
        _cdp_view_at = 0.0
        _game_app = app if app and app != STEAM_APP_ID else 0
        _in_game = bool(_game_app)
        _library_since = 0.0
        # The panel is opened from the QAM: on the library the QAM is open right
        # now, behind the panel. Remember it so the next "..." press is read as
        # "Steam UI closed" instead of "opening a UI over the panel".
        _steam_qam = not _in_game
        _steam_btn = "qam" if _steam_qam else ""
        _start_watcher()

        log.info(
            "show(): build=%s spotify=%s host=%s display=%s panel=%sx%s at %s,%s "
            "root=%sx%s atoms=%s base_app=%s",
            BUILD, xid, host, _env().get("DISPLAY"), panel_w, panel_h,
            panel_x, panel_y, out_w, out_h, ok, _game_app,
        )
        log.info("show(): gamescope args: %s", " ".join(_gamescope_cmdline()))
        return ok


def hide() -> bool:
    """Hide the panel (music keeps playing) and restore desktop geometry."""
    global _xid, _spotify_xid, _host_xid, _shown, _saved_geom
    global _game_app, _input_grabbed, _yielded, _x_grab_rc
    global _steam_qam, _steam_btn, _cdp_view, _cdp_view_at, _in_game
    global _left_down, _left_pt, _cdp_focus_emu, _library_since
    with _state_lock:
        _shown = False
        _game_app = 0
        _in_game = False
        _library_since = 0.0
        _input_grabbed = False
        _yielded = False
        _steam_qam = False
        _steam_btn = ""
        _left_down = False
        _left_pt = None
        _cdp_focus_emu = False
        _cdp_view = None
        _cdp_view_at = 0.0
        _stop_watcher()
        _ungrab_x_pointer()

        d = _host_dpy
        spotify = _spotify_xid
        host = _host_xid
        if d and spotify and host and _parent_of(d, spotify) == host:
            _reparent_to_root(d, spotify)
            _clear_shape(spotify)
        if host:
            _unmark(host)
        _stop_dim()
        _destroy_host()

        # Legacy safety net: if we have no host but a marked Spotify window.
        if not host:
            other = spotify or find_spotify_window()
            if other:
                _unmark(other)
                _clear_shape(other)

        _xid = None
        _spotify_xid = None
        _saved_geom = None
        log.info("hide(): spotify=%s host=%s", spotify, host)
        return True


def toggle() -> bool:
    if is_overlay_active():
        return hide()
    return show()


def cleanup() -> None:
    """Best-effort cleanup used on plugin load/unload."""
    try:
        if _shown:
            hide()
        else:
            _stop_dim()
            _cleanup_stale_host()
    except Exception as e:
        log.warning("cleanup failed: %r", e)


# Names used by main.py's callables.
def toggle_overlay() -> bool:
    return toggle()


def open_overlay() -> bool:
    return show()


def close_overlay() -> bool:
    return hide()


def is_running() -> bool:
    return is_overlay_active()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["open", "close", "toggle", "status"])
    args = parser.parse_args()
    if args.action == "open":
        print(show())
    elif args.action == "close":
        print(hide())
    elif args.action == "toggle":
        print(toggle())
    else:
        print("active" if is_overlay_active() else "hidden")
