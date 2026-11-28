#!/usr/bin/env python3
"""
Semi-transparent dim layer behind the SpotiDeck floating panel.

A plain black GTK window marked GAMESCOPE_EXTERNAL_OVERLAY: gamescope paints
it above the game (zpos 3) but below the interactive Spotify overlay (zpos 4),
and blends it with _NET_WM_WINDOW_OPACITY. It never takes input focus, so the
mouse keeps reaching Spotify.

Run as a separate process by spotify_overlay.py:
    python3 dim_overlay.py <width> <height>
"""

import ctypes
import os
import signal
import sys

os.environ["GDK_BACKEND"] = "x11"
os.environ.pop("WAYLAND_DISPLAY", None)
os.environ.setdefault("NO_AT_BRIDGE", "1")
os.environ.setdefault("GTK_A11Y", "none")
os.environ.setdefault("GSETTINGS_BACKEND", "memory")

try:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk, GLib
except Exception as e:  # pragma: no cover
    print(f"GTK import failed: {e}", file=sys.stderr)
    sys.exit(1)

OPACITY = 0.45
ATOM = b"GAMESCOPE_EXTERNAL_OVERLAY"

try:
    _x11 = ctypes.CDLL("libX11.so.6")
    _x11.XOpenDisplay.restype = ctypes.c_void_p
    _x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    _x11.XInternAtom.restype = ctypes.c_ulong
    _x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
    _x11.XChangeProperty.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
        ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
    ]
    _x11.XFlush.argtypes = [ctypes.c_void_p]
    _x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
except Exception:
    _x11 = None


def _pdeathsig() -> None:
    """Die with the plugin backend instead of leaving a black layer around."""
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        libc.prctl(1, signal.SIGTERM, 0, 0, 0)  # PR_SET_PDEATHSIG
    except Exception:
        pass


def _set_overlay_atom(xid: int) -> bool:
    if _x11 is None:
        return False
    try:
        d = _x11.XOpenDisplay(None)
        if not d:
            return False
        atom = _x11.XInternAtom(d, ATOM, False)
        val = ctypes.c_ulong(1)
        _x11.XChangeProperty(d, xid, atom, 6, 32, 0, ctypes.byref(val), 1)
        _x11.XFlush(d)
        _x11.XCloseDisplay(d)
        return True
    except Exception:
        return False


def main() -> None:
    _pdeathsig()
    width = int(sys.argv[1]) if len(sys.argv) > 1 else 1280
    height = int(sys.argv[2]) if len(sys.argv) > 2 else 800
    xid_file = sys.argv[3] if len(sys.argv) > 3 else ""

    win = Gtk.Window()
    win.set_decorated(False)
    win.set_resizable(False)
    win.set_skip_taskbar_hint(True)
    win.set_skip_pager_hint(True)
    win.set_accept_focus(False)
    win.set_focus_on_map(False)
    win.set_default_size(width, height)
    win.move(0, 0)

    provider = Gtk.CssProvider()
    provider.load_from_data(b"window { background-color: #000000; }")
    win.get_style_context().add_provider(
        provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

    def _announce(widget):
        gw = widget.get_window()
        if not gw:
            return
        _set_overlay_atom(gw.get_xid())
        widget.set_opacity(OPACITY)
        if xid_file:
            try:
                with open(xid_file, "w") as f:
                    f.write(str(gw.get_xid()))
            except Exception:
                pass

    def on_realize(widget):
        _announce(widget)

    def on_map(widget):
        _announce(widget)

    win.connect("realize", on_realize)
    win.connect("map-event", on_map)

    def quit_(*_):
        GLib.idle_add(Gtk.main_quit)

    signal.signal(signal.SIGTERM, quit_)
    signal.signal(signal.SIGINT, quit_)

    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
