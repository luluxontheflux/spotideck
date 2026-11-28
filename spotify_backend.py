"""
Spotify backend for Decky.

Talks to the Spotify Flatpak over MPRIS / D-Bus using `dbus-send` (no external
Python dependencies). All facts here were verified against Spotify
1.2.95 on SteamOS:

  - Read : PlaybackStatus, Metadata, Position, Volume, Shuffle, LoopStatus,
           CanSeek/CanControl/... via a single Properties.GetAll.
  - Write: Volume only.
  - Act  : Play, Pause, PlayPause, Next, Previous, Raise (show window), Quit.
  - NOT supported by Spotify's MPRIS : Seek, SetPosition, setting Shuffle or
    LoopStatus (they silently no-op). Metadata/PlaybackStatus *are* pushed as
    PropertiesChanged signals, so a `dbus-monitor` watcher (see
    watch_player_signals) makes skips instant while a 1 s poll covers Position
    and Volume.
"""

import base64
import json
import os
import pwd
import re
import select
import socket
import struct
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

FLATPAK_ID = "com.spotify.Client"
MPRIS_SERVICE = "org.mpris.MediaPlayer2.spotify"
MPRIS_PATH = "/org/mpris/MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
ROOT_IFACE = "org.mpris.MediaPlayer2"
PROPS_IFACE = "org.freedesktop.DBus.Properties"


def _home_dir() -> str:
    try:
        return pwd.getpwuid(os.getuid()).pw_dir
    except Exception:
        return os.path.expanduser("~")


# Spotify's launcher reads this file and appends its flags to the binary.
# Forcing XWayland is required so gamescope can see the X11 window and paint
# it over the game via GAMESCOPE_EXTERNAL_OVERLAY. The DevTools port (bound to
# 127.0.0.1) gives us the real "Liked Songs" state through Spicetify, which
# MPRIS does not expose.
CDP_PORT = 9222
SPOTIFY_FLAGS = (
    Path(_home_dir()) / ".var/app/com.spotify.Client/config/spotify-flags.conf"
)


# --------------------------------------------------------------------------- #
# Environment
# --------------------------------------------------------------------------- #
def _uid() -> int:
    return os.getuid() if hasattr(os, "getuid") else 1000


def _runtime_dir() -> str:
    # Never trust the inherited value: plugin_loader is a SYSTEM service (root)
    # and may keep root's /run/user/0 even after the plugin drops to `deck`.
    return f"/run/user/{_uid()}"


def _dbus_address() -> str:
    return f"unix:path={_runtime_dir()}/bus"


def _user_env() -> Dict[str, str]:
    """Clean env for child processes (flatpak, xdotool, xprop, dbus-send).

    plugin_loader is a PyInstaller binary: it exports LD_LIBRARY_PATH/LD_PRELOAD
    pointing at its bundled libs, so system binaries can load the wrong
    libraries. Restore the original value (or drop it).
    """
    env = os.environ.copy()
    env["XDG_RUNTIME_DIR"] = _runtime_dir()
    env["DBUS_SESSION_BUS_ADDRESS"] = _dbus_address()
    orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
    if orig is not None:
        env["LD_LIBRARY_PATH"] = orig
    else:
        env.pop("LD_LIBRARY_PATH", None)
    env.pop("LD_PRELOAD", None)
    return env


def _read_proc_environ(pid: int) -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        data = Path(f"/proc/{pid}/environ").read_bytes()
    except Exception:
        return out
    for item in data.split(b"\0"):
        key, sep, value = item.partition(b"=")
        if sep and key in (b"DISPLAY", b"XAUTHORITY"):
            out[key.decode()] = value.decode("utf-8", "ignore")
    return out


def _steam_display_env() -> Dict[str, str]:
    """DISPLAY/XAUTHORITY the running Steam client uses.

    The backend is a system service, so it has no graphical session env. In
    Gaming Mode the compositor is gamescope and the X display is not always
    :0, so we ask Steam itself (which is always on the active display).
    """
    uid = _uid()
    pids: List[int] = []

    # ~/.steampid is the canonical pointer, but it can be stale.
    try:
        raw = (Path(_home_dir()) / ".steampid").read_text().strip()
        if raw.isdigit():
            pids.append(int(raw))
    except Exception:
        pass

    found: List[Tuple[float, int]] = []
    try:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                if entry.stat().st_uid != uid:
                    continue
                if (entry / "comm").read_text().strip() != "steam":
                    continue
                found.append((entry.stat().st_mtime, int(entry.name)))
            except Exception:
                continue
    except Exception:
        pass
    found.sort(reverse=True)  # newest first = active session
    pids.extend(pid for _, pid in found)

    seen = set()
    for pid in pids:
        if pid in seen:
            continue
        seen.add(pid)
        env = _read_proc_environ(pid)
        if env.get("DISPLAY"):
            return env
    return {}


def _xauth_candidates() -> List[str]:
    out: List[str] = []
    try:
        out.extend(str(p) for p in sorted(Path(_runtime_dir()).glob("xauth_*")))
    except Exception:
        pass
    for extra in (Path(_home_dir()) / ".Xauthority",
                  Path("/run/pressure-vessel/Xauthority")):
        try:
            if extra.exists():
                out.append(str(extra))
        except Exception:
            pass
    result: List[str] = []
    for path in out:
        if path not in result:
            result.append(path)
    return result


def _display_candidates() -> List[str]:
    out: List[str] = []
    try:
        for name in sorted(os.listdir("/tmp/.X11-unix")):
            if name.startswith("X") and name[1:].isdigit():
                out.append(":" + name[1:])
    except Exception:
        pass
    return out


def _x_works(display: str, xauth: str) -> bool:
    env = _user_env()
    env["DISPLAY"] = display
    if xauth:
        env["XAUTHORITY"] = xauth
    else:
        env.pop("XAUTHORITY", None)
    try:
        r = subprocess.run(
            ["xdotool", "getdisplaygeometry"],
            env=env, capture_output=True, text=True, timeout=3,
        )
        return r.returncode == 0 and bool(r.stdout.strip())
    except Exception:
        return False


def _active_x_env() -> Dict[str, str]:
    """First (DISPLAY, XAUTHORITY) pair that actually talks to an X server."""
    steam = _steam_display_env()
    displays = _display_candidates()
    steam_display = steam.get("DISPLAY", "")
    if steam_display:
        # The Steam client is by definition on the active session's display:
        # try that one first, then the others.
        if steam_display in displays:
            displays.remove(steam_display)
        displays.insert(0, steam_display)
    elif ":0" in displays:
        displays.remove(":0")
        displays.insert(0, ":0")
    xauths = _xauth_candidates()

    pairs: List[Tuple[str, str]] = []
    if steam_display:
        pairs.append((steam_display, steam.get("XAUTHORITY", "")))
    for display in displays:
        for xauth in [""] + xauths:
            pairs.append((display, xauth))

    seen = set()
    for display, xauth in pairs:
        key = (display, xauth)
        if key in seen:
            continue
        seen.add(key)
        if _x_works(display, xauth):
            return {"DISPLAY": display, "XAUTHORITY": xauth}

    return {
        "DISPLAY": steam_display or ":0",
        "XAUTHORITY": steam.get("XAUTHORITY", ""),
    }


def _graphical_env() -> Dict[str, str]:
    """Environment good enough to start a user Flatpak GUI / drive X11."""
    env = _user_env()
    xenv = _active_x_env()
    env["DISPLAY"] = xenv["DISPLAY"]
    if xenv.get("XAUTHORITY"):
        env["XAUTHORITY"] = xenv["XAUTHORITY"]
    else:
        env.pop("XAUTHORITY", None)

    # Pick the compositor's Wayland socket (gamescope/kwin both expose wayland-N).
    try:
        rt = _runtime_dir()
        for name in sorted(os.listdir(rt)):
            if name.startswith("wayland-") and not name.endswith(".lock"):
                env["WAYLAND_DISPLAY"] = name
                break
    except Exception:
        pass
    return env


def _dbus_call(member: str, *args: str, iface: str = PLAYER_IFACE,
               timeout: float = 4.0) -> Tuple[bool, str]:
    cmd = [
        "dbus-send", "--session", "--print-reply",
        f"--dest={MPRIS_SERVICE}", MPRIS_PATH, f"{iface}.{member}",
        *args,
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           env=_user_env(), timeout=timeout)
        return r.returncode == 0, r.stdout
    except Exception:
        return False, ""


def _dbus_set(prop: str, variant: str) -> bool:
    ok, _ = _dbus_call(
        "Set",
        f"string:{PLAYER_IFACE}",
        f"string:{prop}",
        variant,
        iface=PROPS_IFACE,
    )
    return ok


# --------------------------------------------------------------------------- #
# dbus-send pretty-print parser (tested against live Spotify GetAll output)
# --------------------------------------------------------------------------- #
def _parse_scalar(s: str) -> Any:
    s = s.strip()
    if s.startswith('string "'):
        return s[len('string "'):].rstrip().rstrip('"')
    if s.startswith('object path "'):
        return s[len('object path "'):].strip().strip('"')
    if s.startswith("double "):
        try:
            return float(s.split(None, 1)[1])
        except Exception:
            return 0.0
    if s.split(None, 1)[0] in ("int64", "uint64", "int32", "uint32", "int16", "uint16"):
        try:
            return int(s.split(None, 1)[1])
        except Exception:
            return 0
    if s.startswith("boolean "):
        return s.split(None, 1)[1].strip() == "true"
    if s.startswith("byte "):
        try:
            return int(s.split(None, 1)[1])
        except Exception:
            return 0
    return s


def _parse_block(lines: List[str], i: int) -> Tuple[Any, int]:
    line = lines[i].strip()
    if line.startswith("array ["):
        i += 1
        arr: List[Any] = []
        while i < len(lines) and lines[i].strip() != "]":
            value, i = _parse_block(lines, i)
            arr.append(value)
        return arr, i + 1
    if line.startswith("dict entry("):
        i += 1
        key, i = _parse_block(lines, i)
        value, i = _parse_block(lines, i)
        while i < len(lines) and lines[i].strip() != ")":
            i += 1
        return (key, value), i + 1
    if line.startswith("variant"):
        rest = line[len("variant"):].strip()
        if rest.startswith("array"):
            i += 1
            arr = []
            while i < len(lines) and lines[i].strip() != "]":
                value, i = _parse_block(lines, i)
                arr.append(value)
            return arr, i + 1
        return _parse_scalar(rest), i + 1
    return _parse_scalar(line), i + 1


def parse_getall(text: str) -> Dict[str, Any]:
    lines = [ln.rstrip() for ln in text.splitlines()]
    start = None
    for idx, ln in enumerate(lines):
        if ln.strip().startswith("array ["):
            start = idx
            break
    if start is None:
        return {}
    try:
        value, _ = _parse_block(lines, start)
    except Exception:
        return {}
    result: Dict[str, Any] = {}
    if isinstance(value, list):
        for item in value:
            if isinstance(item, tuple) and len(item) == 2:
                result[item[0]] = item[1]
    return result


# --------------------------------------------------------------------------- #
# Process management
# --------------------------------------------------------------------------- #
def _flatpak_installed() -> bool:
    try:
        r = subprocess.run(
            ["flatpak", "info", FLATPAK_ID],
            capture_output=True, text=True, timeout=8,
            env=_graphical_env(),
        )
        return r.returncode == 0
    except Exception:
        return False


def _find_spotify_pids() -> List[int]:
    """Match only the real Spotify binary (avoid matching our own command line)."""
    pids: List[int] = []
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    cmd = f.read().replace(b"\x00", b" ").decode("utf-8", "ignore")
            except Exception:
                continue
            if "/app/extra/share/spotify/spotify" in cmd and "--type=" not in cmd:
                pids.append(int(pid))
    except Exception:
        pass
    return pids


def is_running() -> bool:
    return len(_find_spotify_pids()) > 0


def in_desktop_mode() -> bool:
    """True when the Plasma desktop session is up (SteamOS Desktop Mode).

    Gaming Mode has no plasmashell: Steam runs inside gamescope. Used to avoid
    relaunching Spotify (and popping its window) while the user is on the
    desktop.
    """
    try:
        return (
            subprocess.run(
                ["pgrep", "-x", "plasmashell"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3,
            ).returncode
            == 0
        )
    except Exception:
        return False


def ensure_x11_mode() -> bool:
    """Force Spotify onto XWayland and enable the local DevTools port.

    The Flatpak launcher appends the lines of `spotify-flags.conf` to the
    Electron binary. Without `--ozone-platform=x11`, Spotify creates a native
    Wayland surface that gamescope cannot composite over the game.
    `--remote-debugging-port` (127.0.0.1 only) is what lets us read and toggle
    "Liked Songs"; MPRIS has no such property.
    """
    wanted = ["--ozone-platform=x11", f"--remote-debugging-port={CDP_PORT}"]
    try:
        SPOTIFY_FLAGS.parent.mkdir(parents=True, exist_ok=True)
        current = ""
        if SPOTIFY_FLAGS.exists():
            current = SPOTIFY_FLAGS.read_text(errors="ignore")
        lines = [l.strip() for l in current.splitlines() if l.strip()]
        changed = False
        for flag in wanted:
            if flag not in lines:
                lines.append(flag)
                changed = True
        if changed:
            SPOTIFY_FLAGS.write_text("\n".join(lines) + "\n")
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# DevTools protocol (Liked Songs)
#
# Spotify is a CEF app: with --remote-debugging-port it exposes the usual CDP
# endpoint on 127.0.0.1. Spicetify is already installed on this Deck and gives
# us the web player's own LibraryAPI, so the like state is the real one (and
# the Spotify window updates immediately, no keystroke injection).
#
# No external dependency: the tiny WebSocket client below is enough for one
# Runtime.evaluate round-trip.
# --------------------------------------------------------------------------- #
_LIKED_JS = (
    "(async()=>{try{const S=window.Spicetify,L=S.Platform&&S.Platform.LibraryAPI;"
    "if(!L||typeof L.contains!=='function')return null;"
    "const uri='spotify:track:%s';"
    # containsSync is a Map lookup; contains() queries when not cached yet.
    "let liked=L.containsSync?L.containsSync(uri):undefined;"
    "if(typeof liked!=='boolean'){const r=await L.contains(uri);"
    "liked=!!(r&&r[0]);}"
    "const it=S.Player&&S.Player.data&&S.Player.data.item;"
    "const same=!!(it&&it.uri===uri);"
    "const canLike=same&&it.metadata?"
    "it.metadata['collection.can_add']==='true':true;"
    "return {liked:liked,canLike:canLike,uri:uri};"
    "}catch(e){return null}})()"
)
_TOGGLE_LIKE_JS = (
    "(async()=>{try{const S=window.Spicetify,L=S.Platform.LibraryAPI;"
    "const uri='spotify:track:%s';"
    "const r=await L.contains(uri);const liked=!!(r&&r[0]);"
    "if(liked)await L.remove({uris:[uri]});else await L.add({uris:[uri]});"
    "return !liked;}catch(e){return null}})()"
)

_cdp_lock = threading.Lock()
_cdp_ws: Tuple[float, str] = (0.0, "")
_liked_cache = {"liked": None, "can": False, "next": 0.0, "force": 0.0}
_liked_lock = threading.Lock()
_liked_refreshing = False
# Like state learned while prefetching the queue: a skip then shows the heart
# immediately instead of waiting for a LibraryAPI round-trip.
_upcoming_liked: Dict[str, bool] = {}
_upcoming_lock = threading.Lock()


def _remember_liked(track_id: str, liked: bool) -> None:
    if not track_id:
        return
    with _upcoming_lock:
        _upcoming_liked[track_id] = bool(liked)
        if len(_upcoming_liked) > 60:
            for key in list(_upcoming_liked)[:20]:
                _upcoming_liked.pop(key, None)


def _known_liked(track_id: str) -> Optional[bool]:
    with _upcoming_lock:
        return _upcoming_liked.get(track_id)


def _cdp_ws_url() -> Optional[str]:
    global _cdp_ws
    now = time.time()
    if _cdp_ws[1] and now - _cdp_ws[0] < 30.0:
        return _cdp_ws[1]
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{CDP_PORT}/json")
        with urllib.request.urlopen(req, timeout=1.5) as r:
            targets = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:
        return None
    for target in targets:
        if target.get("type") != "page":
            continue
        if "xpui.app.spotify.com" not in (target.get("url") or ""):
            continue
        url = target.get("webSocketDebuggerUrl")
        if url:
            _cdp_ws = (now, url)
            return url
    return None


def _ws_connect(url: str, timeout: float):
    m = re.match(r"ws://([^/:]+):(\d+)(/.*)", url)
    if not m:
        raise ValueError("bad ws url")
    host, port, path = m.group(1), int(m.group(2)), m.group(3)
    sock = socket.create_connection((host, port), timeout=timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall(
        (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
         "Upgrade: websocket\r\nConnection: Upgrade\r\n"
         f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
         ).encode()
    )
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            raise IOError("handshake closed")
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    if b" 101 " not in head.split(b"\r\n")[0]:
        raise IOError("handshake refused")
    return sock, rest


def _ws_send(sock, opcode: int, payload: bytes) -> None:
    header = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", n)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", n)
    mask = os.urandom(4)
    header += mask
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes(header) + masked)


def _ws_recv(sock, buf: bytes):
    def fill(n: int) -> bytes:
        nonlocal buf
        while len(buf) < n:
            chunk = sock.recv(65536)
            if not chunk:
                raise IOError("closed")
            buf += chunk
        return buf

    fill(2)
    b0, b1 = buf[0], buf[1]
    op = b0 & 0x0F
    masked = b1 & 0x80
    ln = b1 & 0x7F
    off = 2
    if ln == 126:
        fill(off + 2)
        ln = struct.unpack(">H", buf[off:off + 2])[0]
        off += 2
    elif ln == 127:
        fill(off + 8)
        ln = struct.unpack(">Q", buf[off:off + 8])[0]
        off += 8
    mask = b""
    if masked:
        fill(off + 4)
        mask = buf[off:off + 4]
        off += 4
    fill(off + ln)
    payload = buf[off:off + ln]
    rest = buf[off + ln:]
    if masked:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return bool(b0 & 0x80), op, payload, rest


def _cdp_call(method: str, params: dict, timeout: float = 2.5):
    """One CDP round-trip; returns the `result` object or None."""
    url = _cdp_ws_url()
    if not url:
        return None
    sock = None
    try:
        sock, rest = _ws_connect(url, timeout)
        _ws_send(sock, 0x1, json.dumps({
            "id": 1,
            "method": method,
            "params": params,
        }).encode())
        deadline = time.time() + timeout
        chunks: List[bytes] = []
        while time.time() < deadline:
            fin, op, payload, rest = _ws_recv(sock, rest)
            if op == 0x9:  # ping
                _ws_send(sock, 0xA, payload)
                continue
            if op == 0x8:  # close
                return None
            if op not in (0x0, 0x1):
                continue
            chunks.append(payload)
            if not fin:
                continue
            msg = json.loads(b"".join(chunks).decode("utf-8", "replace"))
            chunks = []
            if msg.get("id") != 1:
                continue
            return msg.get("result") or {}
        return None
    except Exception:
        # A stale target id (page reload, Spotify restart) must not stick.
        global _cdp_ws
        _cdp_ws = (0.0, "")
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _cdp_eval(expr: str, timeout: float = 2.5):
    """Run one JS expression in the Spotify page; None if CDP is unavailable."""
    result = _cdp_call("Runtime.evaluate", {
        "expression": expr,
        "returnByValue": True,
        "awaitPromise": True,
        "userGesture": True,
    }, timeout)
    if not isinstance(result, dict) or "exceptionDetails" in result:
        return None
    return (result.get("result") or {}).get("value")


def get_liked(expected: str = "") -> Tuple[Optional[bool], bool]:
    """(liked, canLike) for the current track, cached ~1.5 s.

    `expected` is the MPRIS track id and the lookup goes through LibraryAPI
    with that exact URI, so a track change never reads the previous track's
    heart while Spotify's page is still switching.
    Returns (None, False) when CDP is not available (Spotify was started
    before the flag was added); the UI then hides the heart instead of lying.
    """
    now = time.time()
    if now < _liked_cache["force"] or now < _liked_cache["next"]:
        return _liked_cache["liked"], _liked_cache["can"]
    if not _ID_RE.fullmatch(expected):
        _liked_cache.update(liked=None, can=False, next=now + 8.0)
        return None, False
    known = _known_liked(expected)
    if known is not None:
        _liked_cache.update(liked=known, can=True, next=now + 1.5)
        return known, True
    with _cdp_lock:
        info = _cdp_eval(_LIKED_JS % expected)
        if not isinstance(info, dict):
            _liked_cache.update(liked=None, can=False, next=time.time() + 8.0)
            return None, False
        liked = bool(info.get("liked"))
        _remember_liked(expected, liked)
        _liked_cache.update(
            liked=liked,
            can=bool(info.get("canLike")),
            next=time.time() + 1.5,
        )
        return _liked_cache["liked"], _liked_cache["can"]


def _refresh_liked_async(expected: str) -> None:
    """Read the like state off the status path (a CDP call takes ~400 ms)."""
    global _liked_refreshing
    with _liked_lock:
        if _liked_refreshing:
            return
        _liked_refreshing = True

    def work() -> None:
        global _liked_refreshing
        try:
            get_liked(expected)
        except Exception:
            pass
        finally:
            with _liked_lock:
                _liked_refreshing = False

    threading.Thread(target=work, name="spotideck-liked", daemon=True).start()


def get_liked_fast(expected: str = "") -> Tuple[Optional[bool], bool, bool]:
    """(liked, canLike, pending) without ever blocking the status push.

    The heart can be ~400 ms late (a CDP round-trip); the track itself is not.
    """
    now = time.time()
    if now < _liked_cache["force"] or now < _liked_cache["next"]:
        return _liked_cache["liked"], _liked_cache["can"], False
    known = _known_liked(expected) if expected else None
    if known is not None:
        _liked_cache.update(liked=known, can=True, next=now + 1.5)
        return known, True, False
    _refresh_liked_async(expected)
    return _liked_cache["liked"], _liked_cache["can"], True


def toggle_like() -> Optional[bool]:
    """Toggle the current track in Liked Songs; returns the new state."""
    expected = track_key(get_status().get("trackId", ""))
    if not _ID_RE.fullmatch(expected):
        return None
    with _cdp_lock:
        value = _cdp_eval(_TOGGLE_LIKE_JS % expected, timeout=4.0)
        now = time.time()
        if not isinstance(value, bool):
            _liked_cache.update(liked=None, can=False, next=now + 8.0)
            return None
        # Keep the optimistic value while Spotify's local metadata catches up.
        _liked_cache.update(liked=value, can=True, force=now + 2.5,
                            next=now + 2.5)
        _remember_liked(expected, value)
        return value


# --------------------------------------------------------------------------- #
# Instant player updates
#
# Spotify's MPRIS *does* emit PropertiesChanged for Metadata and PlaybackStatus
# (verified on 1.2.95), so one `dbus-monitor` process gives instant track
# changes and play/pause without polling. The 1 s poll stays as a fallback and
# for Position/Volume.
# --------------------------------------------------------------------------- #
_META_KEY = b'string "Metadata"'
_STATE_KEYS = (
    b'string "PlaybackStatus"',
    b'string "Shuffle"',
    b'string "LoopStatus"',
)

_SIGNAL_RULE = (
    "type='signal',interface='org.freedesktop.DBus.Properties',"
    "member='PropertiesChanged',path='/org/mpris/MediaPlayer2'"
)


def invalidate_liked() -> None:
    """Forget the previous track's heart: the new one is read in the background."""
    _liked_cache.update(liked=None, can=False, next=0.0)


def track_key(value: Any) -> str:
    """Last id of a track URI (`spotify:track:<id>`) or MPRIS object path."""
    text = str(value or "")
    return text.rsplit(":", 1)[-1].rsplit("/", 1)[-1]


def watch_player_signals(on_change, stop: threading.Event) -> None:
    """Call `on_change(metadata_changed)` on every player signal; in a thread.

    One `dbus-monitor` for the plugin's lifetime: Spotify restarting, or not
    being up yet, is fine -- the session bus is always there.
    """
    while not stop.is_set():
        proc = None
        try:
            proc = subprocess.Popen(
                ["dbus-monitor", "--session", _SIGNAL_RULE],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
                env=_user_env(),
            )
            fd = proc.stdout.fileno()
            buf = b""
            while not stop.is_set():
                try:
                    ready, _, _ = select.select([fd], [], [], 1.0)
                except Exception:
                    break
                if not ready:
                    continue
                chunk = os.read(fd, 8192)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if _META_KEY in line:
                        try:
                            on_change(True)
                        except Exception:
                            pass
                    elif any(key in line for key in _STATE_KEYS):
                        try:
                            on_change(False)
                        except Exception:
                            pass
        except Exception:
            pass
        finally:
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        if not stop.is_set():
            stop.wait(1.0)


# --------------------------------------------------------------------------- #
# Upcoming queue (cover prefetch)
#
# The QAM and the toast show the new track ~60 ms after a skip thanks to MPRIS
# signals, but the cover still has to be downloaded. Spotify's own queue knows
# the next tracks (title/artist/album/art), so the frontend warms the browser
# cache for them and the next skip is instant.
# --------------------------------------------------------------------------- #
_UPCOMING_JS = """(async()=>{
  try{
    const S=window.Spicetify;
    if(!S||!S.Player||!S.Queue) return [];
    const fix=(u)=>typeof u==='string'&&u.indexOf('spotify:image:')===0
      ?'https://i.scdn.co/image/'+u.slice(14):(u||'');
    const out=[];
    for(const item of (S.Queue.nextTracks||[])){
      const ct=item&&item.contextTrack;
      if(!ct||typeof ct.uri!=='string'||ct.uri.indexOf('spotify:track:')!==0)
        continue;
      const m=ct.metadata||{};
      out.push({
        trackId:ct.uri.slice(14),
        title:m.title||'',
        artist:m.artist_name||'',
        album:m.album_title||'',
        artUrl:fix(m.image_large_url||m.image_url||m.image_small_url||''),
        duration:Number(m.duration||0),
        liked:null
      });
      if(out.length>=%d) break;
    }
    // Warm the like state too: LibraryAPI caches it, so the heart is instant
    // on the next skip. Failures just leave liked=null.
    try{
      const L=S.Platform&&S.Platform.LibraryAPI;
      if(L&&typeof L.contains==='function'&&out.length){
        const r=await L.contains(...out.map(t=>'spotify:track:'+t.trackId));
        if(Array.isArray(r)) out.forEach((t,i)=>{t.liked=r[i]===true;});
      }
    }catch(e){}
    return out;
  }catch(e){return [];}
})()"""


def get_upcoming(limit: int = 4) -> List[Dict[str, Any]]:
    """Next tracks of Spotify's queue (cover/title/artist/album/liked)."""
    try:
        value = _cdp_eval(
            _UPCOMING_JS % max(1, min(int(limit), 10)), timeout=4.0
        )
    except Exception:
        return []
    if not isinstance(value, list):
        return []
    items = [
        item for item in value
        if isinstance(item, dict) and item.get("trackId")
    ]
    for item in items:
        liked = item.get("liked")
        if isinstance(liked, bool):
            _remember_liked(item["trackId"], liked)
    return items


# --------------------------------------------------------------------------- #
# Browse (search / artist / album / playlist / library / recent)
#
# Everything runs inside the Spotify page through the same CDP channel as the
# like button, calling the client's own GraphQL and platform APIs. No OAuth
# app, no token to store, and the requests are the same ones the Spotify UI
# makes (the Web API answers 429 with the client's token).
# --------------------------------------------------------------------------- #
_ID_RE = re.compile(r"^[A-Za-z0-9]{1,64}$")

# Helpers injected in every browse expression. The Spotify client exposes its
# own GraphQL layer (Spicetify.GraphQL) and platform APIs, which is what the
# desktop UI itself uses: no OAuth token, no rate-limited Web API.
_BROWSE_PRELUDE = (
    "const S=window.Spicetify;"
    "if(!S||!S.GraphQL||!S.Platform)return {error:'no-spicetify'};"
    "const G=S.GraphQL,P=S.Platform;"
    # Spicetify usually exposes GraphQL.Request; depending on the load order
    # it can be missing while the same wrapper is available on Platform.
    "const R=(typeof G.Request==='function')?G.Request"
    ":(typeof P.GraphQLLoader==='function')?P.GraphQLLoader"
    ":(G.Handler&&G.Context)?G.Handler(G.Context):null;"
    "if(!R)return {error:'no-spicetify'};"
    "const fix=(u)=>typeof u==='string'&&u.indexOf('spotify:image:')===0"
    "?'https://i.scdn.co/image/'+u.slice(14):(u||'');"
    "const src=(a)=>{if(!a||!a.length)return '';"
    "const s=a.slice().sort((x,y)=>((y&&y.height)||0)-((x&&x.height)||0))"
    ".find(x=>x&&x.url);return s?fix(s.url):'';};"
    "const cov=(v)=>{if(!v)return '';"
    "if(v.items)return cov(v.items);"
    "if(!Array.isArray(v))return '';"
    "const w=v.find(x=>x&&x.sources&&x.sources.length);"
    "if(w)return src(w.sources);"
    "const sized=v.filter(x=>x&&x.url&&x.height);"
    "if(sized.length)return fix(sized.sort((x,y)=>y.height-x.height)[0].url);"
    "for(const l of ['xlarge','large','standard','small']){"
    "const x=v.find(i=>i&&i.label===l);if(x&&x.url)return fix(x.url);}"
    "return (v[0]&&v[0].url)?fix(v[0].url):'';};"
    "const names=(a)=>((a&&(a.items||a))||[]).map(x=>"
    "x&&(x.name||(x.profile&&x.profile.name))||'').filter(Boolean).join(', ');"
    "const TR=(t,fb)=>({uri:t.uri||'',name:t.name||'',"
    "sub:names(t.artists)||(t.album&&t.album.artist?t.album.artist.name:'')||'',"
    "img:cov(t.albumOfTrack&&t.albumOfTrack.coverArt&&t.albumOfTrack.coverArt.sources)"
    "||cov(t.album&&t.album.images)||fb||'',kind:'track',"
    "durationMs:Number((t.duration&&(t.duration.totalMilliseconds"
    "||t.duration.milliseconds))||0)});"
    "const AR=(a)=>({uri:a.uri||'',name:(a.profile&&a.profile.name)||a.name||'',"
    "sub:'Artiste',img:cov(a.visuals&&a.visuals.avatarImage&&a.visuals.avatarImage.sources)"
    "||cov(a.images),kind:'artist'});"
    "const year=(d)=>{if(!d)return '';if(d.year)return String(d.year);"
    "return String(d.isoString||'').slice(0,4);};"
    "const AL=(b,ar)=>({uri:b.uri||'',name:b.name||'',"
    "sub:(names(b.artists)||ar||'Album')+(year(b.date)?' · '+year(b.date):''),"
    "img:cov(b.coverArt&&b.coverArt.sources)||cov(b.images),kind:'album'});"
    "const PL=(p)=>{const ow=(p.ownerV2&&p.ownerV2.data&&p.ownerV2.data.name)"
    "||(p.owner&&p.owner.displayName)||'';"
    "return {uri:p.uri||'',name:p.name||'',"
    "sub:'Playlist'+(ow?' · '+ow:''),img:cov(p.images),kind:'playlist'};};"
    # Total durations ("42 min" / "1 h 12"). Albums have no total in GraphQL,
    # so they are summed from their track list; playlists expose it directly.
    "const durTxt=(ms)=>{if(!ms||ms<60000)return '';"
    "const m=Math.round(ms/60000);if(m<60)return m+' min';"
    "const h=Math.floor(m/60),r=m%60;return h+' h'+(r?' '+r:'');};"
    "const albumDur=(u)=>R(G.Definitions.getAlbum,"
    "{uri:u,locale:'fr',offset:0,limit:100})"
    ".then(r=>{const al=r&&r.data&&r.data.albumUnion;"
    "const its=(al&&al.tracksV2&&al.tracksV2.items)||[];let ms=0;"
    "for(const it of its){const d=it&&it.track&&it.track.duration;"
    "ms+=Number((d&&(d.totalMilliseconds||d.milliseconds))||0);}"
    "return ms;}).catch(()=>0);"
    "const plDur=(u)=>P.PlaylistAPI.getMetadata(u)"
    ".then(md=>Number((md&&md.duration&&md.duration.milliseconds)||0))"
    ".catch(()=>0);"
)


def _browse(body: str, timeout: float = 20.0) -> dict:
    expr = ("(async()=>{try{" + _BROWSE_PRELUDE + body
            + "}catch(e){return {error:String((e&&e.message)||e)}}})()")
    value = _cdp_eval(expr, timeout=timeout)
    # The Spotify page can be momentarily busy (startup, track change,
    # Spicetify still injecting); a couple of retries avoid showing
    # "Spotify ne répond pas" for a blip.
    for _ in range(2):
        transient = not isinstance(value, dict) or value.get("error") in (
            "cdp", "no-spicetify", "G.Request is not a function"
        )
        if not transient:
            break
        time.sleep(1.0)
        retry = _cdp_eval(expr, timeout=timeout)
        if isinstance(retry, dict):
            value = retry
    if not isinstance(value, dict):
        return {"error": "cdp"}
    return value


def _is_anonymous() -> bool:
    """True when the Spotify client is not logged in (search returns nothing)."""
    value = _cdp_eval(
        "(window.Spicetify&&Spicetify.Platform&&Spicetify.Platform.Session"
        "&&Spicetify.Platform.Session.isAnonymous)||false",
        timeout=3.0,
    )
    return value is True


def _safe_id(value: Any) -> str:
    return value if isinstance(value, str) and _ID_RE.match(value) else ""


# Spotify replaced the per-type search queries with a single mixed
# "searchModalResults" query (top results, all entity types interleaved).
_SEARCH_VARS = (
    "const vars={searchTerm:%s,offset:0,limit:30,numberOfTopResults:30,"
    "includeAuthors:false};"
)


def search(query: str) -> dict:
    """Tracks / artists / albums / playlists matching a free-text query."""
    q = (query or "").strip()[:120]
    if not q:
        return {"tracks": [], "artists": [], "albums": [], "playlists": []}
    body = (
        (_SEARCH_VARS % json.dumps(q))
        + "const r=await R(G.Definitions.searchModalResults,vars)"
        ".catch(()=>null);"
        "if(!r||!r.data||!r.data.searchV2)return {error:'search-failed'};"
        "const sv=r.data.searchV2;"
        "const items=((sv.topResultsV2||{}).itemsV2)||[];"
        "const out={tracks:[],artists:[],albums:[],playlists:[]};"
        "const seen={tracks:{},artists:{},albums:{},playlists:{}};"
        "for(const it of items){const d=it&&it.item&&it.item.data;"
        "if(!d)continue;let k=null,v=null;"
        "if(d.__typename==='Track'){k='tracks';v=TR(d);}"
        "else if(d.__typename==='Artist'){k='artists';v=AR(d);}"
        "else if(d.__typename==='Album'){k='albums';v=AL(d);}"
        "else if(d.__typename==='Playlist'){k='playlists';v=PL(d);}"
        "if(!k||!v.uri)continue;"
        "if(seen[k][v.uri])continue;seen[k][v.uri]=1;out[k].push(v);}"
        "await Promise.all(out.albums.map(async a=>{"
        "a.durationMs=await albumDur(a.uri);}));"
        "await Promise.all(out.playlists.map(async p=>{"
        "p.durationMs=await plDur(p.uri);}));"
        "return out;"
    )
    # An empty answer right after a launch, a crash or a reconnect is
    # transient (the client is not fully authenticated yet), so retry once
    # before telling the user there is no match.
    res: dict = {}
    for attempt in range(2):
        res = _browse(body)
        if res.get("error"):
            return res
        if any(res.get(k) for k in ("tracks", "artists", "albums", "playlists")):
            return res
        if attempt == 0:
            time.sleep(0.9)
    if _is_anonymous():
        return {"error": "logged-out"}
    return res


def artist(artist_id: str) -> dict:
    """One artist: header, popular tracks, discography (newest first)."""
    i = _safe_id(artist_id)
    if not i:
        return {"error": "bad-id"}
    return _browse(
        "const uri='spotify:artist:%s';" % i
        + "const [ov,dis]=await Promise.all(["
        "R(G.Definitions.queryArtistOverview,"
        "{uri:uri,locale:'fr',includePrerelease:true}).catch(()=>null),"
        "R(G.Definitions.queryArtistDiscographyAll,"
        "{uri:uri,offset:0,limit:100}).catch(()=>null)]);"
        "const a=(ov&&ov.data&&ov.data.artistUnion)||{};"
        "const d=(dis&&dis.data&&dis.data.artistUnion)||{};"
        "const rels=[];"
        "const add=(g)=>{for(const r of ((g&&g.releases&&g.releases.items)||[]))"
        "if(r&&r.uri)rels.push(r);};"
        "for(const g of ((d.discography&&d.discography.all&&d.discography.all.items)||[]))add(g);"
        "if(!rels.length)for(const g of ((a.discography&&a.discography.albums&&a.discography.albums.items)||[]))add(g);"
        "const key=(r)=>{const dt=r.date||{};"
        "return [(dt.year||0),('0'+(dt.month||0)).slice(-2),"
        "('0'+(dt.day||0)).slice(-2)].join('-');};"
        "rels.sort((x,y)=>key(y).localeCompare(key(x)));"
        "const seen={},albums=[];"
        "for(const r of rels){const k=String(r.name||'').toLowerCase();"
        "if(!k||seen[k])continue;seen[k]=1;"
        "const ty=String(r.type||'').toUpperCase();"
        "albums.push({uri:r.uri,name:r.name||'',"
        "sub:(ty==='SINGLE'?'Single':ty==='EP'?'EP':ty==='COMPILATION'?'Compilation':'Album')"
        "+(year(r.date)?' · '+year(r.date):''),"
        "img:cov(r.coverArt&&r.coverArt.sources),kind:'album'});}"
        "await Promise.all(albums.map(async a=>{a.durationMs=await albumDur(a.uri);}));"
        "const top=((a.discography&&a.discography.topTracks"
        "&&a.discography.topTracks.items)||[])"
        ".map(x=>x&&x.track).filter(Boolean).map(x=>TR(x));"
        "return {name:(a.profile&&a.profile.name)||'',"
        "img:cov(a.visuals&&a.visuals.avatarImage&&a.visuals.avatarImage.sources),"
        "sub:(a.stats&&a.stats.followers"
        "?Number(a.stats.followers).toLocaleString('fr-FR')+' abonnés':'Artiste'),"
        "top:top,albums:albums};"
    )


def album(album_id: str) -> dict:
    """One album with its track list."""
    i = _safe_id(album_id)
    if not i:
        return {"error": "bad-id"}
    return _browse(
        "const r=await R(G.Definitions.getAlbum,"
        "{uri:'spotify:album:%s',locale:'fr',offset:0,limit:50});" % i
        + "const al=(r&&r.data&&r.data.albumUnion)||{};"
        "const tracks=((al.tracksV2&&al.tracksV2.items)||[])"
        ".map(x=>x&&x.track).filter(Boolean)"
        ".map(x=>TR(x,cov(al.coverArt&&al.coverArt.sources)));"
        "const total=tracks.reduce((s,t)=>s+(t.durationMs||0),0);"
        "return {name:al.name||'',"
        "img:cov(al.coverArt&&al.coverArt.sources),"
        "sub:(names(al.artists)||'Album')+(year(al.date)?' · '+year(al.date):'')"
        "+(durTxt(total)?' · '+durTxt(total):''),"
        "tracks:tracks};"
    )


def playlist(playlist_id: str) -> dict:
    """One playlist with its tracks."""
    i = _safe_id(playlist_id)
    if not i:
        return {"error": "bad-id"}
    return _browse(
        "const p=await P.PlaylistAPI.getPlaylist('spotify:playlist:%s');" % i
        + "const md=p.metadata||{};"
        "const items=(p.contents&&p.contents.items)||[];"
        "const tracks=items.filter(x=>x&&x.uri&&x.uri.indexOf('spotify:track:')===0)"
        ".map(x=>TR(x,cov(md.images)));"
        "const total=(md.duration&&md.duration.milliseconds)"
        "||tracks.reduce((s,t)=>s+(t.durationMs||0),0);"
        "return {name:md.name||'',img:cov(md.images),"
        "sub:'Playlist'+((md.owner&&md.owner.displayName)?' · '+md.owner.displayName:'')"
        "+(md.totalLength?' · '+md.totalLength+' titres':'')"
        "+(durTxt(total)?' · '+durTxt(total):''),"
        "tracks:tracks};"
    )


def library() -> dict:
    """User playlists + the Liked Songs entry."""
    return _browse(
        "const [root,liked]=await Promise.all(["
        "P.RootlistAPI.getContents().catch(()=>null),"
        "P.LibraryAPI.getTracks({offset:0,limit:1}).catch(()=>null)]);"
        "const pls=[];"
        "const walk=(node)=>{if(!node)return;"
        "for(const it of (node.items||[])){"
        "if(!it)continue;"
        "if(it.type==='folder'){walk(it);continue;}"
        "if(it.type==='playlist'&&it.uri)pls.push(PL(it));}};"
        "walk(root);"
        "await Promise.all(pls.map(async p=>{p.durationMs=await plDur(p.uri);}));"
        "const li=(liked&&liked.items&&liked.items[0])||null;"
        "return {playlists:pls,"
        "liked:{uri:'spotify:collection:tracks',name:'Titres likés',"
        "sub:(liked&&liked.totalLength?liked.totalLength+' titres':'Ma musique'),"
        "img:(li&&li.album)?cov(li.album.images):'',kind:'liked'}};"
    )


def liked_tracks() -> dict:
    """First 100 liked songs."""
    return _browse(
        "const r=await P.LibraryAPI.getTracks({offset:0,limit:100});"
        "const items=(r&&r.items)||[];"
        "return {tracks:items.filter(x=>x&&x.uri&&x.uri.indexOf('spotify:track:')===0)"
        ".map(x=>TR(x))};"
    )


def recent() -> dict:
    """Recently played contexts (albums / playlists / artists)."""
    return _browse(
        "const r=await P.RecentlyPlayedAPI.getContexts();"
        "const items=Array.isArray(r)?r:((r&&r.items)||[]);"
        "const seen={},out=[];"
        "for(const x of items){"
        "if(!x||!x.uri||seen[x.uri])continue;seen[x.uri]=1;"
        "const kind=x.type==='artist'?'artist':x.type==='playlist'?'playlist':'album';"
        "out.push({uri:x.uri,name:x.name||'',"
        "sub:kind==='artist'?'Artiste':(names(x.artists)"
        "||(x.owner&&x.owner.displayName)||(kind==='playlist'?'Playlist':'Album')),"
        "img:cov(x.images),kind:kind});}"
        "await Promise.all(out.map(async o=>{"
        "o.durationMs=o.kind==='album'?await albumDur(o.uri):"
        "o.kind==='playlist'?await plDur(o.uri):0;}));"
        "return {tracks:out};"
    )


def play_uri(uri: str) -> bool:
    """Play a track, album, playlist or artist context in the running client."""
    if not isinstance(uri, str) or not uri.startswith("spotify:"):
        return False
    value = _cdp_eval(
        "(async()=>{try{const S=window.Spicetify;"
        "if(!S||!S.Player||!S.Player.playUri)return false;"
        "await S.Player.playUri(%s);return true;}catch(e){return false}})()"
        % json.dumps(uri),
        timeout=8.0,
    )
    return bool(value)


def _launch_command() -> List[str]:
    cmd = ["flatpak", "run", FLATPAK_ID]
    # Switching Gaming Mode <-> Desktop Mode tears down the X server Spotify is
    # attached to. Chromium then aborts on the XIO error (fatal IO error 11),
    # systemd-coredump hands the core to DrKonqi and Desktop Mode shows a
    # "Spotify crashed" notification. With no core file there is nothing for
    # DrKonqi to report, and no 1 GB dump is written for a crash we cannot
    # avoid. prlimit applies the limit to the whole flatpak/bwrap tree.
    if os.path.exists("/usr/bin/prlimit"):
        cmd = ["/usr/bin/prlimit", "--core=0", "--"] + cmd
    return cmd


def launch(force: bool = False) -> bool:
    """Start Spotify Flatpak detached on the active X display."""
    if is_running() and not force:
        return True
    if not _flatpak_installed():
        return False
    ensure_x11_mode()
    try:
        subprocess.Popen(
            _launch_command(),
            env=_graphical_env(),
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        return True
    except Exception:
        return False


def wait_until_ready(timeout: float = 25.0) -> bool:
    """Wait until MPRIS answers."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if is_running() and mpris_available():
            return True
        time.sleep(0.7)
    return False


def ensure_running() -> bool:
    ensure_x11_mode()
    if is_running() and mpris_available():
        return True
    if not is_running():
        launch()
    return wait_until_ready()


def mpris_available() -> bool:
    ok, out = _dbus_call("Get", f"string:{PLAYER_IFACE}",
                         "string:PlaybackStatus", iface=PROPS_IFACE, timeout=3.0)
    return ok and "variant" in out


# --------------------------------------------------------------------------- #
# Status
# --------------------------------------------------------------------------- #
def _empty_status(connected: bool = False, connecting: bool = False) -> Dict[str, Any]:
    return {
        "connected": connected,
        "connecting": connecting,
        "playing": False,
        "title": "",
        "artist": "",
        "album": "",
        "artUrl": "",
        "trackId": "",
        "duration": 0,
        "position": 0,
        "volume": 1.0,
        "canSeek": False,
        "canControl": False,
        "shuffle": False,
        "loopStatus": "None",
        "rate": 1.0,
        "liked": None,
        "canLike": False,
    }


def get_status() -> Dict[str, Any]:
    ok, out = _dbus_call("GetAll", f"string:{PLAYER_IFACE}", iface=PROPS_IFACE)
    if not ok or not out:
        return _empty_status(connected=False,
                             connecting=is_running() and not mpris_available())

    props = parse_getall(out)
    if not props:
        return _empty_status(connected=False)

    meta = props.get("Metadata")
    meta_dict: Dict[str, Any] = {}
    if isinstance(meta, list):
        for item in meta:
            if isinstance(item, tuple) and len(item) == 2:
                meta_dict[item[0]] = item[1]

    artist = meta_dict.get("xesam:artist", "")
    if isinstance(artist, list):
        artist = ", ".join(str(a) for a in artist)

    length_us = meta_dict.get("mpris:length", 0) or 0
    position_us = props.get("Position", 0) or 0
    try:
        duration_ms = int(length_us) // 1000
    except Exception:
        duration_ms = 0
    try:
        position_ms = int(position_us) // 1000
    except Exception:
        position_ms = 0

    status = props.get("PlaybackStatus", "Stopped")
    return {
        "connected": True,
        "connecting": False,
        "playing": status == "Playing",
        "title": str(meta_dict.get("xesam:title", "")),
        "artist": str(artist),
        "album": str(meta_dict.get("xesam:album", "")),
        "artUrl": str(meta_dict.get("mpris:artUrl", "")),
        "trackId": str(meta_dict.get("mpris:trackid", "")),
        "duration": duration_ms,
        "position": position_ms,
        "volume": float(props.get("Volume", 1.0) or 1.0),
        "canSeek": bool(props.get("CanSeek", False)),
        "canControl": bool(props.get("CanControl", True)),
        "shuffle": bool(props.get("Shuffle", False)),
        "loopStatus": str(props.get("LoopStatus", "None")),
        "rate": float(props.get("Rate", 1.0) or 1.0),
        "liked": None,
        "canLike": False,
    }


# --------------------------------------------------------------------------- #
# Controls (only what Spotify actually supports)
# --------------------------------------------------------------------------- #
def play() -> bool:
    return _dbus_call("Play")[0]


def pause() -> bool:
    return _dbus_call("Pause")[0]


def next_track() -> bool:
    return _dbus_call("Next")[0]


def previous_track() -> bool:
    return _dbus_call("Previous")[0]


def set_volume(volume: float) -> bool:
    v = max(0.0, min(1.0, float(volume)))
    return _dbus_set("Volume", f"variant:double:{v}")


# Spotify's MPRIS interface does not implement Seek/SetPosition, but the web
# player (which we already drive through Spicetify for Liked Songs) does.
_SEEK_JS = "(Spicetify.Player.seek(%d), true)"
# setShuffle + return the target state: toggleShuffle()/getShuffle() in the
# same expression reads the old value (the change is applied asynchronously).
_TOGGLE_SHUFFLE_JS = (
    "((cur) => { Spicetify.Player.setShuffle(!cur); return !cur; })"
    "(Spicetify.Player.getShuffle())"
)


def seek(position_ms: int) -> bool:
    """Seek inside the current track (milliseconds)."""
    try:
        value = int(position_ms)
    except Exception:
        return False
    if value < 0:
        value = 0
    with _cdp_lock:
        return bool(_cdp_eval(_SEEK_JS % value, timeout=3.0))


def toggle_shuffle() -> Optional[bool]:
    """Toggle shuffle; returns the new state (None if CDP is unavailable)."""
    with _cdp_lock:
        value = _cdp_eval(_TOGGLE_SHUFFLE_JS, timeout=3.0)
    return value if isinstance(value, bool) else None


def quit_app() -> bool:
    ok, _ = _dbus_call("Quit", iface=ROOT_IFACE)
    return ok
