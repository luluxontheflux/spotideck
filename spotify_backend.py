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
_liked_cache = {
    "track": "", "liked": None, "can": False, "next": 0.0, "force": 0.0
}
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


def _sync_liked_track(key: str) -> None:
    """Forget the cached heart when the track really changed.

    A metadata signal also fires on seeks and on a like toggle; those keep the
    same track id, so the heart stays on screen instead of blinking off.
    """
    if key and _liked_cache.get("track") != key:
        _liked_cache.update(
            track=key, liked=None, can=False, next=0.0, force=0.0
        )


def get_liked(expected: str = "") -> Tuple[Optional[bool], bool]:
    """(liked, canLike) for the current track, cached ~1.5 s.

    `expected` is the MPRIS track id and the lookup goes through LibraryAPI
    with that exact URI, so a track change never reads the previous track's
    heart while Spotify's page is still switching.
    Returns (None, False) when CDP is not available (Spotify was started
    before the flag was added); the UI then hides the heart instead of lying.
    """
    now = time.time()
    _sync_liked_track(track_key(expected))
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
    key = track_key(expected)
    _sync_liked_track(key)
    if now < _liked_cache["force"] or now < _liked_cache["next"]:
        return _liked_cache["liked"], _liked_cache["can"], False
    known = _known_liked(key) if key else None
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
        _liked_cache.update(track=expected, liked=value, can=True,
                            force=now + 2.5, next=now + 2.5)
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


def invalidate_liked(expected: str = "") -> None:
    """Re-read the heart in the background without making it blink off.

    A metadata signal fires on seeks, volume changes and like toggles too, not
    only on track changes. When the track id is unchanged the cached value is
    kept while the fresh CDP read lands; only a real track change clears it.
    """
    key = track_key(expected)
    if key and key != _liked_cache.get("track"):
        _liked_cache.update(
            track=key, liked=None, can=False, next=0.0, force=0.0
        )
        return
    if key:
        _liked_cache["next"] = 0.0
    else:
        _liked_cache.update(liked=None, can=False, next=0.0)


def track_key(value: Any) -> str:
    """Last id of a track URI (`spotify:track:<id>`) or MPRIS object path."""
    text = str(value or "")
    return text.rsplit(":", 1)[-1].rsplit("/", 1)[-1]


# --------------------------------------------------------------------------- #
# Per-track context cache (album + artists + avatar)
#
# MPRIS only exposes display strings. The QAM's "Album" / "Artist" shortcuts
# need the real URIs, so they come from Spicetify. Upcoming tracks are filled
# from Spotify's queue metadata (no CDP round-trip), played tracks stay in the
# cache: a skip therefore finds the artists/album instantly, and the toast no
# longer has to wait for them.
# --------------------------------------------------------------------------- #
_CTX_TTL = 600.0
_CTX_MAX = 20
_ctx_by_track: Dict[str, Dict[str, Any]] = {}
_ctx_lock = threading.Lock()
_ctx_refreshing = ""
_ctx_ready_cb = None
# MPRIS never reports Shuffle back (Spotify leaves the property false even
# after setShuffle). Keep the value Spicetify reports / we set instead.
_shuffle_lock = threading.Lock()
_shuffle_value: Optional[bool] = None
_shuffle_can: Optional[bool] = None


def _remember_shuffle(value: Any, can: Any = None) -> None:
    global _shuffle_value, _shuffle_can
    with _shuffle_lock:
        if isinstance(value, bool):
            _shuffle_value = value
        if isinstance(can, bool):
            _shuffle_can = can


def get_shuffle_cached() -> Optional[bool]:
    with _shuffle_lock:
        return _shuffle_value


def get_shuffle_can_cached() -> Optional[bool]:
    with _shuffle_lock:
        return _shuffle_can


def _trim_contexts_locked() -> None:
    now = time.time()
    for key in [
        k for k, v in _ctx_by_track.items()
        if now - v.get("at", 0.0) > _CTX_TTL
    ]:
        _ctx_by_track.pop(key, None)
    if len(_ctx_by_track) <= _CTX_MAX:
        return
    oldest = sorted(
        _ctx_by_track,
        key=lambda k: _ctx_by_track[k].get("at", 0.0),
    )[: len(_ctx_by_track) - _CTX_MAX]
    for key in oldest:
        _ctx_by_track.pop(key, None)


def _remember_context(
    key: str,
    album: str,
    artists: List[Dict[str, str]],
    artist_img: Optional[str] = None,
) -> None:
    """Cache one track's album/artists (and optionally its avatar)."""
    if not key:
        return
    with _ctx_lock:
        old = _ctx_by_track.get(key) or {}
        _ctx_by_track[key] = {
            "album": album,
            "artists": artists,
            # Upcoming tracks keep the avatar if it was already fetched.
            "artistImg": old.get("artistImg", "")
            if artist_img is None else artist_img,
            "at": time.time(),
        }
        _trim_contexts_locked()


def set_context_ready_callback(cb) -> None:
    """Called (from the context thread) once artists/avatar land in the cache.

    The plugin uses it to wake the status poll immediately, so the toast and
    the QAM get the full artist list without waiting for the next tick.
    """
    global _ctx_ready_cb
    _ctx_ready_cb = cb


def _notify_context_ready() -> None:
    cb = _ctx_ready_cb
    if cb is not None:
        try:
            cb()
        except Exception:
            pass


# Fast part: track, album, every credited artist, the shuffle state and the
# surrounding queue. No network/GraphQL here: the toast can list all artists as
# soon as the track changes, and the next/previous tracks are cached before
# they play (so a skip never waits for a CDP round-trip).
_CTX_JS = """(async()=>{try{
  const S=window.Spicetify;
  const d=S&&S.Player&&S.Player.data;
  const it=d&&d.item;
  if(!it)return null;
  const artistsOf=(meta)=>{
    const out=[];
    for(let i=0;i<8;i++){
      const sfx=i?(':'+i):'';
      const name=meta['artist_name'+sfx];
      const uri=meta['artist_uri'+sfx];
      if(!name||!uri)break;
      out.push({name:String(name),uri:String(uri)});
    }
    return out;
  };
  const fromItem=(item)=>{
    const meta=(item&&item.metadata)||{};
    let artists=(Array.isArray(item&&item.artists)?item.artists:[])
      .map(a=>({name:String(a.name||''),uri:String(a.uri||'')}))
      .filter(a=>a.uri);
    if(!artists.length)artists=artistsOf(meta);
    return {track:String((item&&item.uri)||''),
      album:String((item&&item.album&&item.album.uri)||meta.album_uri||''),
      artists:artists};
  };
  const cur=fromItem(it);
  const queue=(list)=>((Array.isArray(list)?list:[]).slice(0,6)
    .map(x=>x&&x.contextTrack).filter(Boolean).map(fromItem)
    .filter(x=>x.track));
  const res=(S.Player.data&&S.Player.data.restrictions)||{};
  return {track:cur.track,album:cur.album,artists:cur.artists,
    shuffle:!!(S.Player.getShuffle&&S.Player.getShuffle()),
    canShuffle:res.canToggleShuffle!==false,
    next:queue(S.Queue&&S.Queue.nextTracks),
    prev:queue(S.Queue&&S.Queue.prevTracks)};
}catch(e){return null}})()"""

# Slow part: the primary artist's avatar for the "Artist" shortcut. Fetched
# after the artists so nothing ever waits on GraphQL to know who is credited.
_AVATAR_JS = """(async()=>{try{
  const S=window.Spicetify;
  const G=S&&S.GraphQL,P=S&&S.Platform;
  const R=G?((typeof G.Request==='function')?G.Request
    :(typeof P.GraphQLLoader==='function')?P.GraphQLLoader
    :(G.Handler&&G.Context)?G.Handler(G.Context):null):null;
  if(!R)return '';
  const fix=(u)=>typeof u==='string'&&u.indexOf('spotify:image:')===0
    ?'https://i.scdn.co/image/'+u.slice(14):(u||'');
  const cov=(v)=>{
    if(!v)return '';
    if(typeof v==='string')return fix(v);
    if(v.items)return cov(v.items);
    if(!Array.isArray(v))return '';
    const sized=v.filter(x=>x&&x.url&&x.height);
    if(sized.length)return fix(sized.sort((x,y)=>y.height-x.height)[0].url);
    return (v[0]&&v[0].url)?fix(v[0].url):'';
  };
  const LOC=(S.Locale&&S.Locale.getLocale)?S.Locale.getLocale():'en';
  const r=await R(G.Definitions.queryArtistOverview,
    {uri:%s,locale:LOC,includePrerelease:true});
  const au=(r&&r.data&&r.data.artistUnion)||{};
  return cov(au.visuals&&au.visuals.avatarImage
    &&au.visuals.avatarImage.sources)||cov(au.images)||'';
}catch(e){return ''}})()"""


def _clean_artists(value: Any) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for artist in value or []:
        if not isinstance(artist, dict):
            continue
        uri = str(artist.get("uri") or "")
        if uri:
            out.append(
                {"name": str(artist.get("name") or ""), "uri": uri}
            )
    return out


def _refresh_context_async(key: str) -> None:
    global _ctx_refreshing
    with _ctx_lock:
        if _ctx_refreshing == key:
            return
        _ctx_refreshing = key

    def work() -> None:
        global _ctx_refreshing
        try:
            with _cdp_lock:
                value = _cdp_eval(_CTX_JS, timeout=6.0)
            if not (isinstance(value, dict)
                    and track_key(value.get("track", "")) == key):
                return
            artists = _clean_artists(value.get("artists"))
            _remember_context(
                key, str(value.get("album") or ""), artists
            )
            _remember_shuffle(value.get("shuffle"), value.get("canShuffle"))
            # Cache the queue around the current track: the next/previous
            # tracks then have their artists and album ready before they
            # play, so a skip is instant (no CDP wait for the toast).
            for group in ("next", "prev"):
                for item in value.get(group) or []:
                    if not isinstance(item, dict):
                        continue
                    other = track_key(item.get("track", ""))
                    if other and other != key:
                        _remember_context(
                            other,
                            str(item.get("album") or ""),
                            _clean_artists(item.get("artists")),
                        )
            # Artists are in: wake the poll so the toast/QAM can show them
            # right away, before the avatar lookup even starts.
            _notify_context_ready()
            with _ctx_lock:
                cached = _ctx_by_track.get(key) or {}
                need_avatar = not cached.get("artistImg")
                still_current = _ctx_refreshing == key
            first = artists[0] if artists else None
            if first and need_avatar and still_current:
                with _cdp_lock:
                    img = _cdp_eval(
                        _AVATAR_JS % json.dumps(first["uri"]), timeout=4.0
                    )
                if isinstance(img, str) and img:
                    updated = False
                    with _ctx_lock:
                        entry = _ctx_by_track.get(key)
                        if entry is not None:
                            entry["artistImg"] = img
                            updated = True
                    if updated:
                        _notify_context_ready()
        except Exception:
            pass
        finally:
            with _ctx_lock:
                if _ctx_refreshing == key:
                    _ctx_refreshing = ""

    threading.Thread(target=work, name="spotideck-ctx", daemon=True).start()


def refresh_context(expected: str = "") -> None:
    """Refresh the context (and queue prefetch) after a track change."""
    key = track_key(expected)
    if key:
        _refresh_context_async(key)


def get_track_context(expected: str = "") -> Dict[str, Any]:
    """(album URI, artists[{name,uri}], avatar) for the current track.

    Never blocks. Prefetched queue entries return instantly; a cache miss
    triggers the CDP read in the background and lands on a later push.
    """
    key = track_key(expected)
    if not key:
        return {"album": "", "artists": [], "artistImg": ""}
    now = time.time()
    with _ctx_lock:
        entry = _ctx_by_track.get(key)
        if entry is not None:
            entry["at"] = now
            album = str(entry.get("album") or "")
            artists = list(entry.get("artists") or [])
            artist_img = str(entry.get("artistImg") or "")
        else:
            album, artists, artist_img = "", [], ""
    if entry is None:
        _refresh_context_async(key)
    return {"album": album, "artists": artists, "artistImg": artist_img}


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
_PLAYLIST_URI_RE = re.compile(r"^spotify:playlist:[A-Za-z0-9]{1,64}$")
_CONTEXT_URI_RE = re.compile(
    r"^spotify:(track|album|artist|playlist|collection):[A-Za-z0-9]+$"
)

# --------------------------------------------------------------------------- #
# UI language
#
# The QAM follows the language of the running Spotify Flatpak. Spicetify
# exposes it as a short code ("en", "fr", "fr-FR"); only English and French
# are translated, every other locale falls back to English.
# --------------------------------------------------------------------------- #
_LOCALE_CACHE: Dict[str, Any] = {
    "at": 0.0, "raw": "en", "lang": "en", "tag": "en-US", "known": False,
}

_LABELS: Dict[str, Dict[str, str]] = {
    "en": {
        "artist": "Artist",
        "album": "Album",
        "playlist": "Playlist",
        "single": "Single",
        "ep": "EP",
        "compilation": "Compilation",
        "followers": "{n} followers",
        "liked": "Liked songs",
        "myMusic": "My music",
        "tracks": "{n} tracks",
    },
    "fr": {
        "artist": "Artiste",
        "album": "Album",
        "playlist": "Playlist",
        "single": "Single",
        "ep": "EP",
        "compilation": "Compilation",
        "followers": "{n} abonnés",
        "liked": "Titres likés",
        "myMusic": "Ma musique",
        "tracks": "{n} titres",
    },
}


def _spotify_locale() -> Dict[str, Any]:
    """Language of the Spotify page, cached (short TTL when CDP is not ready)."""
    now = time.time()
    if now < float(_LOCALE_CACHE["at"] or 0):
        return _LOCALE_CACHE
    value = _cdp_eval(
        "(()=>{try{const L=window.Spicetify&&Spicetify.Locale;"
        "const v=(L&&typeof L.getLocale==='function')?L.getLocale():'';"
        "return String(v||navigator.language||'en');}"
        "catch(e){return 'en';}})()",
        timeout=3.0,
    )
    known = isinstance(value, str) and bool(value)
    raw = value if known else "en"
    lang = "fr" if raw.lower().startswith("fr") else "en"
    tag = "fr-FR" if lang == "fr" else "en-US"
    # If Spicetify was not injected yet, retry soon instead of caching the
    # English fallback for the whole session.
    ttl = 30.0 if known else 5.0
    _LOCALE_CACHE.update(
        at=now + ttl, raw=raw, lang=lang, tag=tag, known=known
    )
    return _LOCALE_CACHE


def get_locale() -> dict:
    """Language of the running Spotify Flatpak (for the frontend i18n)."""
    loc = _spotify_locale()
    return {"locale": loc["raw"], "known": bool(loc.get("known"))}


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
    "if(typeof v==='string')return fix(v);"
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
    "const fmt=(s,n)=>String(s||'').split('{n}').join(String(n));"
    "const TR=(t,fb)=>({uri:t.uri||'',name:t.name||'',"
    "sub:names(t.artists)||(t.album&&t.album.artist?t.album.artist.name:'')||'',"
    "img:cov(t.albumOfTrack&&t.albumOfTrack.coverArt&&t.albumOfTrack.coverArt.sources)"
    "||cov(t.album&&t.album.images)||fb||'',kind:'track',"
    "durationMs:Number((t.duration&&(t.duration.totalMilliseconds"
    "||t.duration.milliseconds))||0)});"
    "const AR=(a)=>({uri:a.uri||'',name:(a.profile&&a.profile.name)||a.name||'',"
    "sub:L.artist,img:cov(a.visuals&&a.visuals.avatarImage&&a.visuals.avatarImage.sources)"
    "||cov(a.images),kind:'artist'});"
    "const year=(d)=>{if(!d)return '';if(d.year)return String(d.year);"
    "return String(d.isoString||'').slice(0,4);};"
    "const AL=(b,ar)=>({uri:b.uri||'',name:b.name||'',"
    "sub:(names(b.artists)||ar||L.album)+(year(b.date)?' · '+year(b.date):''),"
    "img:cov(b.coverArt&&b.coverArt.sources)||cov(b.images),kind:'album'});"
    "const PL=(p)=>{const ow=(p.ownerV2&&p.ownerV2.data&&p.ownerV2.data.name)"
    "||(p.owner&&p.owner.displayName)||'';"
    "return {uri:p.uri||'',name:p.name||'',"
    "sub:L.playlist+(ow?' · '+ow:''),img:cov(p.images),kind:'playlist',"
    "canAdd:p.canAdd!==false};};"
    # Total durations as m:ss / h:mm:ss. Albums have no total in GraphQL, so
    # they are summed from their track list; playlists expose it directly.
    "const durTxt=(ms)=>{if(!ms||ms<0)return '';"
    "const t=Math.floor(ms/1000),h=Math.floor(t/3600),"
    "m=Math.floor((t%3600)/60),s=t%60;"
    "const p=(n)=>String(n).padStart(2,'0');"
    "return h>0?h+':'+p(m)+':'+p(s):m+':'+p(s);};"
    "const albumTracks=(u)=>R(G.Definitions.getAlbum,"
    "{uri:u,locale:LOC,offset:0,limit:100})"
    ".then(r=>{const al=r&&r.data&&r.data.albumUnion;"
    "const its=(al&&al.tracksV2&&al.tracksV2.items)||[];"
    "const byUri={};let ms=0;"
    "for(const it of its){const tr=it&&it.track;if(!tr)continue;"
    "const d=tr.duration;"
    "const v=Number((d&&(d.totalMilliseconds||d.milliseconds))||0);"
    "if(tr.uri&&v)byUri[tr.uri]=v;ms+=v;}"
    "return {total:ms,byUri:byUri};})"
    ".catch(()=>({total:0,byUri:{}}));"
    "const albumDur=(u)=>albumTracks(u).then(d=>d.total);"
    "const plDur=(u)=>P.PlaylistAPI.getMetadata(u)"
    ".then(md=>Number((md&&md.duration&&md.duration.milliseconds)||0))"
    ".catch(()=>0);"
)


def _browse(body: str, timeout: float = 20.0, retries: int = 2) -> dict:
    loc = _spotify_locale()
    labels = dict(_LABELS.get(loc["lang"], _LABELS["en"]))
    labels["tag"] = loc["tag"]
    expr = (
        "(async()=>{try{" + _BROWSE_PRELUDE
        + "const L=" + json.dumps(labels) + ";"
        + "const LOC=" + json.dumps(loc["lang"]) + ";"
        + body
        + "}catch(e){return {error:String((e&&e.message)||e)}}})()"
    )
    value = _cdp_eval(expr, timeout=timeout)
    # The Spotify page can be momentarily busy (startup, track change,
    # Spicetify still injecting); a couple of retries avoid showing
    # "Spotify ne répond pas" for a blip. Writes pass retries=0: a timed-out
    # add/create may already have been applied server-side, and retrying would
    # duplicate it.
    for _ in range(max(0, retries)):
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
        "const albumMaps={};"
        "await Promise.all(out.albums.map(async a=>{"
        "const d=await albumTracks(a.uri);a.durationMs=d.total;"
        "albumMaps[a.uri]=d.byUri;}));"
        "await Promise.all(out.playlists.map(async p=>{"
        "p.durationMs=await plDur(p.uri);}));"
        # Search tracks carry no duration in searchModalResults, but their
        # album does. Match tracks to album results by cover art (the album
        # object there has no URI), then reuse the maps already fetched.
        "const byCover={};"
        "for(const a of out.albums){if(a.img)byCover[a.img]=a.uri;}"
        "const durs={};"
        "for(const u of Object.values(byCover)){"
        "const m=albumMaps[u];if(m)for(const k in m)durs[k]=m[k];}"
        "for(const t of out.tracks){"
        "if(!t.durationMs&&durs[t.uri])t.durationMs=durs[t.uri];}"
        # Last resort for tracks whose album is not in the album results:
        # getTrack returns the exact duration for a single track URI.
        "const left=out.tracks.filter(t=>!t.durationMs&&t.uri);"
        "await Promise.all(left.map(async t=>{"
        "try{const r=await R(G.Definitions.getTrack,{uri:t.uri,locale:LOC});"
        "const u=r&&r.data&&r.data.trackUnion;"
        "const d=u&&u.duration;"
        "const ms=Number((d&&(d.totalMilliseconds||d.milliseconds))||0);"
        "if(ms)t.durationMs=ms;}catch(e){}}));"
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
        "{uri:uri,locale:LOC,includePrerelease:true}).catch(()=>null),"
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
        "sub:(ty==='SINGLE'?L.single:ty==='EP'?L.ep:"
        "ty==='COMPILATION'?L.compilation:L.album)"
        "+(year(r.date)?' · '+year(r.date):''),"
        "img:cov(r.coverArt&&r.coverArt.sources),kind:'album'});}"
        "await Promise.all(albums.map(async a=>{a.durationMs=await albumDur(a.uri);}));"
        "const top=((a.discography&&a.discography.topTracks"
        "&&a.discography.topTracks.items)||[])"
        ".map(x=>x&&x.track).filter(Boolean).map(x=>TR(x));"
        "return {name:(a.profile&&a.profile.name)||'',"
        "img:cov(a.visuals&&a.visuals.avatarImage&&a.visuals.avatarImage.sources),"
        "sub:(a.stats&&a.stats.followers"
        "?fmt(L.followers,Number(a.stats.followers).toLocaleString(L.tag))"
        ":L.artist),"
        "top:top,albums:albums};"
    )


def album(album_id: str) -> dict:
    """One album with its track list."""
    i = _safe_id(album_id)
    if not i:
        return {"error": "bad-id"}
    return _browse(
        "const r=await R(G.Definitions.getAlbum,"
        "{uri:'spotify:album:%s',locale:LOC,offset:0,limit:50});" % i
        + "const al=(r&&r.data&&r.data.albumUnion)||{};"
        "const tracks=((al.tracksV2&&al.tracksV2.items)||[])"
        ".map(x=>x&&x.track).filter(Boolean)"
        ".map(x=>TR(x,cov(al.coverArt&&al.coverArt.sources)));"
        "const total=tracks.reduce((s,t)=>s+(t.durationMs||0),0);"
        "return {name:al.name||'',"
        "img:cov(al.coverArt&&al.coverArt.sources),"
        "sub:(names(al.artists)||L.album)+(year(al.date)?' · '+year(al.date):'')"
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
        "sub:L.playlist+((md.owner&&md.owner.displayName)?' · '+md.owner.displayName:'')"
        "+(md.totalLength?' · '+fmt(L.tracks,md.totalLength):'')"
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
        "liked:{uri:'spotify:collection:tracks',name:L.liked,"
        "sub:(liked&&liked.totalLength?fmt(L.tracks,liked.totalLength):L.myMusic),"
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
        "sub:kind==='artist'?L.artist:(names(x.artists)"
        "||(x.owner&&x.owner.displayName)"
        "||(kind==='playlist'?L.playlist:L.album)),"
        "img:cov(x.images),kind:kind});}"
        "await Promise.all(out.map(async o=>{"
        "o.durationMs=o.kind==='album'?await albumDur(o.uri):"
        "o.kind==='playlist'?await plDur(o.uri):0;}));"
        "return {tracks:out};"
    )


# --------------------------------------------------------------------------- #
# "Add to playlist" (QAM picker)
#
# The picker lists the user's rootlist playlists and marks which ones already
# contain the current track. Membership is checked in the Spotify page (the
# only place with the right session), in parallel, and cached for a few seconds
# so reopening the picker on the same track is instant.
# --------------------------------------------------------------------------- #
_PICKER_CACHE: Dict[str, Any] = {"key": "", "at": 0.0, "data": None}


def _track_uri(value: Any) -> str:
    """Normalise an MPRIS track id / URI to `spotify:track:<id>`."""
    text = str(value or "").strip()
    if text.startswith("spotify:track:") or text.startswith("spotify:local:"):
        return text
    # Other Spotify entity types (episode, show, …) are not playlist tracks.
    if text.startswith("spotify:"):
        return ""
    # MPRIS object paths look like /com/spotify/track/<id>.
    if "/" in text and "/track/" not in text:
        return ""
    key = track_key(text)
    return ("spotify:track:" + key) if _safe_id(key) else ""


def _playlist_uri(value: Any) -> str:
    text = str(value or "").strip()
    return text if _PLAYLIST_URI_RE.match(text) else ""


def _track_uris(value: Any) -> List[str]:
    """One track id, or several separated by commas (album "add to playlist")."""
    out: List[str] = []
    for part in str(value or "").split(","):
        uri = _track_uri(part.strip())
        if uri:
            out.append(uri)
    return out


def _invalidate_picker_cache() -> None:
    _PICKER_CACHE["key"] = ""
    _PICKER_CACHE["at"] = 0.0
    _PICKER_CACHE["data"] = None


def playlist_picker(track: str) -> dict:
    """User playlists, each flagged `contains` for the given track(s)."""
    uris = _track_uris(track)
    if not uris:
        return {"error": "bad-track"}
    uri = ",".join(uris)

    now = time.time()
    cached = _PICKER_CACHE
    if cached["key"] == uri and now - float(cached["at"] or 0) < 4.0:
        data = cached["data"]
        if isinstance(data, dict):
            return data

    body = (
        "const tracks=%s;" % json.dumps(uris)
        + "const root=await P.RootlistAPI.getContents().catch(()=>null);"
        "if(!root)return {error:'rootlist'};"
        "const pls=[];"
        "const walk=(node)=>{if(!node)return;"
        "for(const it of (node.items||[])){"
        "if(!it)continue;"
        "if(it.type==='folder'){walk(it);continue;}"
        "if(it.type==='playlist'&&it.uri)pls.push(PL(it));}};"
        "walk(root);"
        "await Promise.all(pls.map(async p=>{"
        "try{const d=await P.PlaylistAPI.getPlaylist(p.uri);"
        "const items=(d&&d.contents&&d.contents.items)||[];"
        "p.contains=tracks.every(t=>items.some(x=>x&&x.uri===t));"
        "}catch(e){p.contains=null;}"
        "}));"
        "return {playlists:pls};"
    )
    res = _browse(body, timeout=35.0)
    if not res.get("error"):
        _PICKER_CACHE.update({"key": uri, "at": time.time(), "data": res})
    return res


def playlist_add(track: str, playlist: str) -> dict:
    """Append one track (or a comma-separated list) to one playlist."""
    uris = _track_uris(track)
    pl = _playlist_uri(playlist)
    if not uris or not pl:
        return {"error": "bad-id"}
    res = _browse(
        "const ts=%s,u=%s;" % (json.dumps(uris), json.dumps(pl))
        # Adding a whole album: skip the tracks that are already in the
        # playlist so a second tap cannot create duplicates.
        + "let add=ts;"
        "if(ts.length>1){"
        "const d=await P.PlaylistAPI.getPlaylist(u).catch(()=>null);"
        "const have=new Set((((d&&d.contents&&d.contents.items)||[]))"
        ".map(x=>x&&x.uri));"
        "add=ts.filter(t=>!have.has(t));}"
        "if(!add.length)return {ok:true,count:0};"
        "try{await P.PlaylistAPI.add(u,add,{});return {ok:true,count:add.length};}"
        "catch(e){return {error:String((e&&e.message)||e)};}",
        timeout=25.0,
        retries=0,
    )
    if res.get("ok"):
        _invalidate_picker_cache()
    return res


def playlist_remove(track: str, playlist: str) -> dict:
    """Remove every occurrence of one or several tracks from one playlist."""
    uris = _track_uris(track)
    pl = _playlist_uri(playlist)
    if not uris or not pl:
        return {"error": "bad-id"}
    res = _browse(
        "const ts=%s,u=%s;" % (json.dumps(uris), json.dumps(pl))
        + "const d=await P.PlaylistAPI.getPlaylist(u);"
        "const items=((d&&d.contents&&d.contents.items)||[])"
        ".filter(x=>x&&ts.indexOf(x.uri)>=0);"
        "if(!items.length)return {ok:true,removed:0};"
        "await P.PlaylistAPI.remove(u,items);"
        "return {ok:true,removed:items.length};",
        timeout=25.0,
        retries=0,
    )
    if res.get("ok"):
        _invalidate_picker_cache()
    return res


def playlist_create(name: str, track: str) -> dict:
    """Create a playlist, then add the current track(s) to it."""
    clean = (name or "").strip()[:100]
    if not clean:
        return {"error": "bad-name"}
    uris = _track_uris(track)
    res = _browse(
        "const n=%s,ts=%s;" % (json.dumps(clean), json.dumps(uris))
        # The options object is required: createPlaylist(name) destructures
        # `before` from undefined and fails before sending the request.
        + "const uri=await P.RootlistAPI.createPlaylist(n,{});"
        "if(!uri)return {error:'create-failed'};"
        "let added=false,addError=null;"
        "if(ts.length){try{await P.PlaylistAPI.add(uri,ts,{});added=true;}"
        "catch(e){addError=String((e&&e.message)||e);}}"
        "let md=await P.PlaylistAPI.getMetadata(uri).catch(()=>null);"
        # Spotify builds the cover just after the first track is added; one
        # short retry avoids returning an empty image for a brand-new playlist.
        "if(!md||!((md.images&&md.images.length)||md.image)){"
        "await new Promise(r=>setTimeout(r,800));"
        "md=await P.PlaylistAPI.getMetadata(uri).catch(()=>md);}"
        "return {playlist:{uri:uri,name:(md&&md.name)||n,"
        "sub:L.playlist,img:cov(md&&md.images)||cov(md&&md.image),"
        "kind:'playlist',contains:added,canAdd:true},added:added,"
        "addError:addError?String(addError):null};",
        timeout=35.0,
        retries=0,
    )
    # The playlist list changed even if the track add failed.
    _invalidate_picker_cache()
    return res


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


# --------------------------------------------------------------------------- #
# Native-looking context menus
#
# The QAM cannot host Spotify's own right-click menu, so the entries are
# rebuilt from the same platform APIs and the labels come from Spotify's own
# translation table (English or French, following the running client).
# --------------------------------------------------------------------------- #
_CONTEXT_CSS = (
    "const T=(P.Translations||{});"
    "const tr=(k,fb)=>{let v=T[k];"
    "if(v&&typeof v==='object')v=v.other||v.one;"
    "return v?String(v):fb;};"
    "const add=(list,id,label,group)=>list.push({id:id,label:label,group:group||''});"
    "const saved=async(u)=>{try{const r=await P.LibraryAPI.contains(u);"
    "return !!(r&&r[0]);}catch(e){return false;}};"
    "const inSet=async(s,u)=>{try{"
    "const r=await P.CollectionPlatformAPI.contains(s,[u]);"
    "return !!(r&&r[0]);}catch(e){return false;}};"
)


def context_menu(uri: str, context: str = "") -> dict:
    """Entries of Spotify's right-click menu, with the live toggle states."""
    if not isinstance(uri, str) or not _CONTEXT_URI_RE.match(uri):
        return {"error": "bad-uri"}
    body = _CONTEXT_CSS + """
const u=%s,ctx=%s;
const kind=u.split(':')[1]||'';
const items=[];const data={kind:kind,uri:u,items:items};
const share=(label)=>add(items,'share',label,'share');
if(kind==='track'){
  const d=await R(G.Definitions.getTrack,{uri:u,locale:LOC}).catch(()=>null);
  const t=(d&&d.data&&d.data.trackUnion)||{};
  const ly=!!t.saved;
  const albumUri=(t.albumOfTrack&&t.albumOfTrack.uri)||'';
  const artistUri=((t.firstArtist&&t.firstArtist.items&&
    t.firstArtist.items[0]&&t.firstArtist.items[0].uri))||'';
  const ign=await inSet('ignoreinrecs',u);
  data.title=t.name||'';data.albumUri=albumUri;
  data.artistUri=artistUri;
  data.shareUrl=((t.sharingInfo&&t.sharingInfo.shareUrl)||'');
  add(items,'add-to-playlist',
    tr('contextmenu.add-to-playlist','Add to playlist'),'main');
  add(items,ly?'unlike':'like',ly?
    tr('remove_from_your_liked_songs','Remove from your Liked Songs'):
    tr('save_to_your_liked_songs','Save to your Liked Songs'),'main');
  add(items,'queue',tr('contextmenu.add-to-queue','Add to queue'),'main');
  const ctxKind=(ctx.split(':')[1]||'');
  if(ctx&&ctx!==u){
    const hidden=await (async()=>{try{
      const r=await P.FeedbackAPI._client.contains(
        {contextUri:ctx,uri:[u]});
      return !!(r&&r.banFound&&r.banFound[0]);
    }catch(e){return false;}})();
    const fb=hidden?(ctxKind==='album'?
      tr('web-player.feedback.show-in-album','Show in this album'):
      ctxKind==='playlist'?
      tr('web-player.feedback.show-in-playlist','Show in this playlist'):
      tr('web-player.feedback.hide-song','Hide this song')):(ctxKind==='album'?
      tr('web-player.feedback.hide-in-album','Hide in this album'):
      ctxKind==='playlist'?
      tr('web-player.feedback.hide-in-playlist','Hide in this playlist'):
      tr('web-player.feedback.hide-song','Hide this song'));
    add(items,hidden?'show':'hide',fb,'context');
  }
  add(items,ign?'include':'exclude',ign?
    tr('contextmenu.include-in-recommendations',
      'Include in your taste profile'):
    tr('contextmenu.exclude-from-recommendations',
      'Exclude from your taste profile'),'feedback');
  add(items,'sleep',tr('web-player.sleep-timer.npv.submenu.label',
    'Sleep timer'),'sleep');
  add(items,'radio',tr('contextmenu.go-to-song-radio',
    'Go to song radio'),'go');
  if(artistUri)add(items,'artist',tr('contextmenu.go-to-artist',
    'Go to artist'),'go');
  if(albumUri&&albumUri!==ctx)add(items,'album',
    tr('contextmenu.go-to-album','Go to album'),'go');
  add(items,'credits',tr('contextmenu.show-credits','View credits'),'credits');
  share(tr('contextmenu.share','Share'));
  return data;
}
if(kind==='album'){
  const d=await R(G.Definitions.getAlbum,
    {uri:u,locale:LOC,offset:0,limit:200}).catch(()=>null);
  const a=(d&&d.data&&d.data.albumUnion)||{};
  const ly=!!a.saved;
  const artistUri=((a.artists&&a.artists.items&&
    a.artists.items[0]&&a.artists.items[0].uri))||'';
  const artistName=((a.artists&&a.artists.items&&
    a.artists.items[0]&&a.artists.items[0].profile&&
    a.artists.items[0].profile.name))||'';
  const tracks=(((a.tracksV2&&a.tracksV2.items)||[])
    .map(x=>x&&x.track&&x.track.uri).filter(Boolean));
  data.title=a.name||'';data.artistUri=artistUri;
  data.artistName=artistName;data.trackIds=tracks;
  data.shareUrl=((a.sharingInfo&&a.sharingInfo.shareUrl)||'');
  add(items,ly?'unsave':'save',ly?
    tr('contextmenu.remove-from-library','Remove from Your Library'):
    tr('contextmenu.add-to-library','Add to Your Library'),'main');
  add(items,'queue',tr('contextmenu.add-to-queue','Add to queue'),'main');
  if(artistUri)add(items,'radio',
    tr('contextmenu.go-to-artist-radio','Go to artist radio'),'go');
  add(items,'add-to-playlist',
    tr('contextmenu.add-to-playlist','Add to playlist'),'main');
  add(items,'download',tr('contextmenu.download','Download'),'download');
  share(tr('contextmenu.share','Share'));
  return data;
}
if(kind==='artist'){
  const d=await R(G.Definitions.queryArtistOverview,
    {uri:u,locale:LOC,includePrerelease:true}).catch(()=>null);
  const a=(d&&d.data&&d.data.artistUnion)||{};
  const ly=!!a.saved;const ban=await inSet('artistban',u);
  data.title=(a.profile&&a.profile.name)||'';
  data.shareUrl=((a.sharingInfo&&a.sharingInfo.shareUrl)||'');
  add(items,ly?'unfollow':'follow',ly?
    tr('contextmenu.unfollow','Unfollow'):
    tr('contextmenu.follow','Follow'),'main');
  add(items,ban?'unban':'ban',ban?
    tr('artist.ban-label.unban','Allow this artist to play'):
    tr('artist.ban-label.ban',"Don't play this artist"),'main');
  add(items,'radio',
    tr('contextmenu.go-to-artist-radio','Go to artist radio'),'go');
  add(items,'report',tr('contextmenu.report','Report'),'report');
  share(tr('contextmenu.share','Share'));
  return data;
}
if(kind==='playlist'){
  const md=await P.PlaylistAPI.getMetadata(u).catch(()=>null)||{};
  const ly=md.isSaved!==false?await saved(u):false;
  data.title=md.name||'';
  data.shareUrl=((md.sharingInfo&&md.sharingInfo.shareUrl)||'');
  add(items,ly?'unsave':'save',ly?
    tr('contextmenu.remove-from-library','Remove from Your Library'):
    tr('contextmenu.add-to-library','Add to Your Library'),'main');
  add(items,'queue',tr('contextmenu.add-to-queue','Add to queue'),'main');
  add(items,'download',tr('contextmenu.download','Download'),'download');
  share(tr('contextmenu.share','Share'));
  return data;
}
return {error:'bad-uri'};
""" % (json.dumps(uri), json.dumps(context or ""))
    return _browse(body, timeout=30.0, retries=0)


_CONTEXT_ACTIONS = {
    "like", "unlike", "save", "unsave", "follow", "unfollow",
    "exclude", "include", "ban", "unban", "hide", "show", "queue",
    "download", "undownload", "copy-link", "copy-uri", "copy-embed",
    "radio", "report", "credits",
}


def context_action(action: str, uri: str, context: str = "") -> dict:
    """Run one of the entries returned by context_menu()."""
    if action not in _CONTEXT_ACTIONS:
        return {"error": "bad-action"}
    if not isinstance(uri, str) or not _CONTEXT_URI_RE.match(uri):
        return {"error": "bad-uri"}
    body = (
        "const u=%s,ctx=%s,act=%s;" % (
            json.dumps(uri), json.dumps(context or ""), json.dumps(action)
        )
        + "const kind=u.split(':')[1]||'';"
        "const ok=()=>({ok:true});"
        "if(act==='like'||act==='save'||act==='follow'){"
        "await P.LibraryAPI.add({uris:[u]});return ok();}"
        "if(act==='unlike'||act==='unsave'||act==='unfollow'){"
        "await P.LibraryAPI.remove({uris:[u]});return ok();}"
        "if(act==='exclude'){"
        "await P.CollectionPlatformAPI.add('ignoreinrecs',[u]);return ok();}"
        "if(act==='include'){"
        "await P.CollectionPlatformAPI.remove('ignoreinrecs',[u]);return ok();}"
        "if(act==='ban'){"
        "await P.CollectionPlatformAPI.add('artistban',[u]);"
        "await P.LibraryAPI.remove({uris:[u],silent:true}).catch(()=>{});"
        "return ok();}"
        "if(act==='unban'){"
        "await P.CollectionPlatformAPI.remove('artistban',[u]);return ok();}"
        "if(act==='hide'){"
        "const F=P.FeedbackAPI;"
        "await F.addContextTrackBan(ctx,u);return ok();}"
        "if(act==='show'){"
        "const F=P.FeedbackAPI;"
        "await F.removeContextTrackBan(ctx,u);return ok();}"
        "if(act==='download'){"
        "await P.OfflineAPI.addDownload(u);return ok();}"
        "if(act==='undownload'){"
        "await P.OfflineAPI.removeDownload(u);return ok();}"
        "if(act==='copy-uri'){"
        "await P.ClipboardAPI.copy(u);return {ok:true,url:u};}"
        "if(act==='copy-embed'){"
        "const url='https://open.spotify.com/embed/'+kind+'/'+"
        "u.split(':').pop();"
        "const code='<iframe style=\"border-radius:12px\" src=\"'+url+'\" "
        "width=\"100%\" height=\"352\" frameborder=\"0\" allowfullscreen=\"\" "
        "allow=\"autoplay; clipboard-write; encrypted-media; fullscreen; "
        "picture-in-picture\" loading=\"lazy\"></iframe>';"
        "await P.ClipboardAPI.copy(code);return {ok:true,url:code};}"
        "if(act==='report'){"
        "const url=await P.ReportAPI.getReportURL(u).catch(()=>'');"
        "return url?{ok:true,url:url}:{error:'no-report'};}"
        "if(act==='queue'){"
        "let uris=[u];"
        "if(kind==='album'){"
        "const d=await R(G.Definitions.getAlbum,"
        "{uri:u,locale:LOC,offset:0,limit:500}).catch(()=>null);"
        "const al=(d&&d.data&&d.data.albumUnion)||{};"
        "uris=(((al.tracksV2&&al.tracksV2.items)||[])"
        ".map(x=>x&&x.track&&x.track.uri).filter(Boolean));}"
        "else if(kind==='playlist'){"
        "const d=await P.PlaylistAPI.getPlaylist(u).catch(()=>null);"
        "uris=((((d&&d.contents&&d.contents.items)||[]))"
        ".map(x=>x&&x.uri)"
        ".filter(x=>typeof x==='string'&&x.indexOf('spotify:track:')===0));}"
        "if(!uris.length)return {error:'empty'};"
        "await P.PlayerAPI.addToQueue(uris);"
        "return {ok:true,count:uris.length};}"
        "if(act==='radio'){"
        "const url='https://spclient.wg.spotify.com/inspiredby-mix/v2/"
        "seed_to_playlist/'+u+'?response-format=json';"
        "const r=await S.CosmosAsync.get(url);"
        "const pl=(r&&r.mediaItems&&r.mediaItems[0]&&"
        "r.mediaItems[0].uri)||'';"
        "return pl?{ok:true,playlist:pl}:{error:'no-radio'};}"
        "if(act==='copy-link'){"
        "let url='';"
        "if(kind==='track'){"
        "const d=await R(G.Definitions.getTrack,{uri:u,locale:LOC})"
        ".catch(()=>null);"
        "const t=(d&&d.data&&d.data.trackUnion)||{};"
        "url=(t.sharingInfo&&t.sharingInfo.shareUrl)||'';}"
        "else if(kind==='album'){"
        "const d=await R(G.Definitions.getAlbum,"
        "{uri:u,locale:LOC,offset:0,limit:1}).catch(()=>null);"
        "const a=(d&&d.data&&d.data.albumUnion)||{};"
        "url=(a.sharingInfo&&a.sharingInfo.shareUrl)||'';}"
        "else if(kind==='artist'){"
        "const d=await R(G.Definitions.queryArtistOverview,"
        "{uri:u,locale:LOC,includePrerelease:true}).catch(()=>null);"
        "const a=(d&&d.data&&d.data.artistUnion)||{};"
        "url=(a.sharingInfo&&a.sharingInfo.shareUrl)||'';}"
        "if(!url){url='https://open.spotify.com/'+kind+'/'+u.split(':').pop();}"
        "await P.ClipboardAPI.copy(url);return {ok:true,url:url};}"
        "if(act==='credits'){"
        "const d=await R(G.Definitions.queryTrackCreditsModal,"
        "{trackUri:u,contributorsLimit:100,contributorsOffset:0})"
        ".catch(()=>null);"
        "const t=(d&&d.data&&d.data.trackUnion)||{};"
        "const ct=(t.creditsTrait&&t.creditsTrait.contributors&&"
        "t.creditsTrait.contributors.items)||[];"
        "const groups=[];const seen={};"
        "for(const c of ct){"
        "const g=(c.roleGroup&&c.roleGroup.name)||'Credits';"
        "if(!seen[g]){seen[g]={name:g,entries:[]};groups.push(seen[g]);}"
        "seen[g].entries.push({name:c.name||'',role:c.role||''});}"
        "return {ok:true,groups:groups};}"
        "return {error:'bad-action'};"
    )
    res = _browse(body, timeout=35.0, retries=0)
    if action in ("like", "unlike", "save", "unsave", "follow", "unfollow"):
        _invalidate_picker_cache()
    return res


# --------------------------------------------------------------------------- #
# Sleep timer
#
# Options match Spotify's own submenu: 5/10/15/30/45 minutes, 1 hour, end of
# the current track, or off. A daemon thread pauses playback; "end of track"
# watches the MPRIS track id (and the position as a fallback).
# --------------------------------------------------------------------------- #
_SLEEP_LOCK = threading.Lock()
_SLEEP = {"token": 0, "mode": "", "end": 0.0, "track": ""}


def _sleep_reset(token: int) -> None:
    with _SLEEP_LOCK:
        if _SLEEP["token"] == token:
            _SLEEP.update(mode="", end=0.0, track="")


def _sleep_minutes(token: int, seconds: float) -> None:
    end = time.time() + seconds
    while True:
        time.sleep(0.5)
        with _SLEEP_LOCK:
            if _SLEEP["token"] != token:
                return
        if time.time() >= end:
            pause()
            _sleep_reset(token)
            return


def _sleep_track(token: int, track_id: str) -> None:
    while True:
        time.sleep(0.6)
        with _SLEEP_LOCK:
            if _SLEEP["token"] != token:
                return
        st = get_status()
        current = str(st.get("trackId") or "")
        # MPRIS prefixes the id with the instance name; compare the tail.
        cur_id = current.split(":")[-1]
        want_id = track_id.split(":")[-1]
        if cur_id and want_id and cur_id != want_id:
            pause()
            _sleep_reset(token)
            return
        duration = int(st.get("duration") or 0)
        position = int(st.get("position") or 0)
        if duration and position and position >= duration - 900:
            pause()
            _sleep_reset(token)
            return


def sleep_timer(choice: Any) -> dict:
    """Set/cancel Spotify's sleep timer.

    `choice` is "off", "track", or a number of minutes (5, 10, 15, 30, 45,
    60). Returns the state the timer ended up in.
    """
    with _SLEEP_LOCK:
        token = int(_SLEEP["token"]) + 1
        _SLEEP.update(token=token, mode="", end=0.0, track="")
    if choice in (None, "", "off", 0):
        return {"mode": "off"}
    if choice == "track":
        st = get_status()
        track_id = str(st.get("trackId") or "")
        with _SLEEP_LOCK:
            _SLEEP.update(mode="track", track=track_id)
        threading.Thread(
            target=_sleep_track, args=(token, track_id), daemon=True
        ).start()
        return {"mode": "track"}
    try:
        minutes = float(choice)
    except (TypeError, ValueError):
        return {"error": "bad-choice"}
    if minutes <= 0:
        return {"mode": "off"}
    seconds = minutes * 60.0
    with _SLEEP_LOCK:
        _SLEEP.update(mode="minutes", end=time.time() + seconds)
    threading.Thread(
        target=_sleep_minutes, args=(token, seconds), daemon=True
    ).start()
    return {"mode": "minutes", "minutes": minutes}


def sleep_timer_status() -> dict:
    with _SLEEP_LOCK:
        mode = _SLEEP["mode"]
        end = float(_SLEEP["end"] or 0.0)
    if mode == "minutes":
        return {"mode": mode, "remaining": max(0, int(end - time.time()))}
    return {"mode": mode or "off"}


def open_url(url: str) -> bool:
    """Open an http(s) link in the desktop browser (share / report links)."""
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return False
    try:
        subprocess.Popen(
            ["xdg-open", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except Exception:
        return False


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
        "albumUri": "",
        "artists": [],
        "artistImg": "",
        "artUrl": "",
        "trackId": "",
        "duration": 0,
        "position": 0,
        "volume": 1.0,
        "canSeek": False,
        "canControl": False,
        "shuffle": False,
        "canShuffle": True,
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
    # Spotify's MPRIS leaves Shuffle at false even after setShuffle, so the
    # value Spicetify reports (or the one we just set) wins when we have it.
    shuffle = bool(props.get("Shuffle", False))
    cached_shuffle = get_shuffle_cached()
    if cached_shuffle is not None:
        shuffle = cached_shuffle
    cached_can = get_shuffle_can_cached()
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
        "shuffle": shuffle,
        "canShuffle": True if cached_can is None else cached_can,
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
# setShuffle is async and can be refused by Spotify (a radio/autoplay context
# answers "Command failed ... autoplay,endless_context,radio"). Await it, then
# report the state Spicetify actually ended up in instead of the requested one.
_TOGGLE_SHUFFLE_JS = """(async()=>{try{
  const P=Spicetify.Player;
  if(!P||!P.origin)return null;
  const want=!P.getShuffle();
  await P.origin.setShuffle(want);
  for(let i=0;i<20;i++){
    if(P.getShuffle()===want)return want;
    await new Promise(r=>setTimeout(r,100));
  }
  return !!P.getShuffle();
}catch(e){return null}})()"""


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
        value = _cdp_eval(_TOGGLE_SHUFFLE_JS, timeout=5.0)
    if isinstance(value, bool):
        _remember_shuffle(value)
        return value
    return None


def quit_app() -> bool:
    ok, _ = _dbus_call("Quit", iface=ROOT_IFACE)
    return ok


# --------------------------------------------------------------------------- #
# Audio balance (Spotify vs the rest of the system)
#
# A symmetric "party chat mix" for the QAM. At 50 both sides keep their normal
# volume; moving right attenuates every non-Spotify media stream, moving left
# attenuates Spotify. Only attenuation is applied, so nothing can clip.
#
# Voice chat (Discord / Vesktop / Steamcord, media.role=communication) and
# notification/UI sounds are never touched: the mix cannot silence friends or
# Steam's own sounds. Nothing is applied while no Spotify stream exists, and
# the level is persisted so the watcher can re-apply it to new streams.
# --------------------------------------------------------------------------- #

MIX_NEUTRAL = 50


def _pactl(*args: str) -> str:
    """Run `pactl` and return stdout, or "" on any failure."""
    try:
        proc = subprocess.run(
            ["pactl", *args],
            capture_output=True,
            text=True,
            timeout=4,
            env=_user_env(),
        )
        if proc.returncode != 0:
            return ""
        return proc.stdout
    except Exception:
        return ""


_MIX_STATE: Dict[str, Any] = {
    "mix": MIX_NEUTRAL,
    "touched": {},     # sink-input index -> {identity, original, applied}
    "baselines": {},   # application key -> {original, applied} (persisted)
    "active": False,
    "loaded": False,
}
_MIX_LOCK = threading.RLock()
_MIX_STATE_DIR = ""


def _mix_state_path() -> Path:
    base = _MIX_STATE_DIR or os.path.expanduser("~/.config/spotideck")
    return Path(base) / "audio_mix.json"


def mix_levels(mix: int) -> Tuple[int, int]:
    """Return (spotify %, rest %) for a 0..100 slider (50 = 100/100)."""
    try:
        m = max(0, min(100, int(mix)))
    except Exception:
        m = MIX_NEUTRAL
    return min(100, m * 2), min(100, (100 - m) * 2)


def _mix_volume_list(si: Dict[str, Any]) -> List[int]:
    out: List[int] = []
    volumes = si.get("volume") or {}
    if not isinstance(volumes, dict):
        return out
    for value in volumes.values():
        try:
            pct = str(value.get("value_percent", "100%")).rstrip("%")
            out.append(max(0, min(100, round(float(pct)))))
        except Exception:
            out.append(100)
    return out


def _mix_set_volume(index: str, volumes: List[int]) -> None:
    if not volumes:
        return
    _pactl("set-sink-input-volume", index,
           *[f"{max(0, min(100, int(v)))}%" for v in volumes])


def _mix_props(si: Dict[str, Any]) -> Dict[str, Any]:
    props = si.get("properties") or {}
    return props if isinstance(props, dict) else {}


def _mix_blob(si: Dict[str, Any]) -> str:
    props = _mix_props(si)
    return " ".join(
        str(props.get(key, ""))
        for key in ("application.name", "application.id",
                    "application.process.binary", "media.name")
    ).lower()


def _mix_is_spotify(si: Dict[str, Any]) -> bool:
    return "spotify" in _mix_blob(si)


def _mix_is_voice(si: Dict[str, Any]) -> bool:
    """Discord / Vesktop / Steamcord or any communication stream."""
    role = str(_mix_props(si).get("media.role", "")).lower()
    if role in ("communication", "phone", "voice"):
        return True
    blob = _mix_blob(si)
    return any(word in blob for word in ("discord", "vesktop", "steamcord"))


def _mix_is_notification(si: Dict[str, Any]) -> bool:
    role = str(_mix_props(si).get("media.role", "")).lower()
    return role in ("event", "notification")


def _mix_key(si: Dict[str, Any]) -> str:
    props = _mix_props(si)
    return str(props.get("application.id")
               or props.get("application.process.binary")
               or props.get("application.name") or "")


def _mix_identity(si: Dict[str, Any]) -> Tuple[str, str, str, str]:
    props = _mix_props(si)
    return (
        str(si.get("client", "")),
        str(props.get("application.process.id", "")),
        str(props.get("application.process.binary", "")),
        str(props.get("media.name", "")),
    )


def _mix_restore_stream(index: str, saved: Dict[str, Any],
                        current: List[int]) -> None:
    """Put a stream back to its baseline, but never override an external change."""
    original = saved.get("original") or []
    applied = saved.get("applied") or []
    if original and current == applied:
        _mix_set_volume(index, original)


def _mix_save_locked() -> None:
    try:
        path = _mix_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "mix": int(_MIX_STATE["mix"]),
            "baselines": _MIX_STATE["baselines"],
        }
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass


def audio_mix_load(state_dir: str = "") -> None:
    """Load the persisted level/baselines once. Safe to call repeatedly."""
    global _MIX_STATE_DIR
    with _MIX_LOCK:
        if state_dir:
            _MIX_STATE_DIR = state_dir
        if _MIX_STATE.get("loaded"):
            return
        _MIX_STATE["loaded"] = True
        try:
            data = json.loads(_mix_state_path().read_text(encoding="utf-8"))
            _MIX_STATE["mix"] = max(
                0, min(100, int(data.get("mix", MIX_NEUTRAL)))
            )
            baselines: Dict[str, Dict[str, List[int]]] = {}
            raw = data.get("baselines")
            if isinstance(raw, dict):
                for key, val in raw.items():
                    if not isinstance(key, str) or not isinstance(val, dict):
                        continue
                    original = [
                        max(0, min(100, int(v)))
                        for v in val.get("original", [])
                        if isinstance(v, (int, float))
                    ]
                    applied = [
                        max(0, min(100, int(v)))
                        for v in val.get("applied", [])
                        if isinstance(v, (int, float))
                    ]
                    if original:
                        baselines[key] = {
                            "original": original,
                            "applied": applied or list(original),
                        }
            _MIX_STATE["baselines"] = baselines
        except Exception:
            pass


def _mix_require_loaded() -> None:
    if not _MIX_STATE.get("loaded"):
        audio_mix_load()


def audio_mix_wanted() -> bool:
    """True while the mix is off-centre or baselines remain to be restored."""
    with _MIX_LOCK:
        _mix_require_loaded()
        return (int(_MIX_STATE["mix"]) != MIX_NEUTRAL
                or bool(_MIX_STATE["baselines"]))


def _mix_payload() -> Dict[str, Any]:
    spotify, others = mix_levels(_MIX_STATE["mix"])
    return {
        "mix": int(_MIX_STATE["mix"]),
        "spotify": spotify,
        "others": others,
        "active": bool(_MIX_STATE.get("active")),
    }


def get_audio_mix() -> dict:
    with _MIX_LOCK:
        _mix_require_loaded()
        return _mix_payload()


def apply_audio_mix() -> dict:
    """Reconcile every PipeWire playback stream with the current mix."""
    with _MIX_LOCK:
        _mix_require_loaded()
        touched: Dict[str, Dict[str, Any]] = _MIX_STATE["touched"]
        baselines: Dict[str, Dict[str, List[int]]] = _MIX_STATE["baselines"]
        try:
            inputs = json.loads(
                _pactl("--format=json", "list", "sink-inputs") or "[]"
            )
        except Exception:
            return _mix_payload()
        if not isinstance(inputs, list):
            inputs = []

        present = {str(si.get("index")) for si in inputs}
        for index in list(touched):
            if index not in present:
                touched.pop(index, None)

        # Only active when Spotify is actually present: attenuating the game
        # while Spotify is closed would just make everything quieter.
        active = (int(_MIX_STATE["mix"]) != MIX_NEUTRAL
                  and any(_mix_is_spotify(si) for si in inputs))
        spotify_gain, others_gain = mix_levels(_MIX_STATE["mix"])

        for si in inputs:
            index = str(si.get("index"))
            volumes = _mix_volume_list(si)
            if not volumes:
                continue
            identity = _mix_identity(si)
            saved = touched.get(index)
            if saved and saved.get("identity") != identity:
                touched.pop(index, None)
                saved = None

            # Voice chat and UI/notification sounds are out of scope.
            if _mix_is_notification(si) or _mix_is_voice(si):
                if saved:
                    _mix_restore_stream(index, saved, volumes)
                touched.pop(index, None)
                continue

            key = _mix_key(si)

            if not active:
                if saved:
                    _mix_restore_stream(index, saved, volumes)
                    touched.pop(index, None)
                else:
                    # WirePlumber may have restored the reduced volume we set
                    # on a previous stream of the same app: undo it.
                    base = baselines.get(key)
                    if base and volumes == base.get("applied"):
                        _mix_set_volume(index, base.get("original") or volumes)
                        baselines.pop(key, None)
                continue

            gain = spotify_gain if _mix_is_spotify(si) else others_gain
            if saved is None:
                base = baselines.get(key)
                if base and volumes == base.get("applied"):
                    original = list(base.get("original") or volumes)
                else:
                    original = list(volumes)
                saved = {
                    "identity": identity,
                    "original": original,
                    "applied": list(volumes),
                }
            elif volumes != saved.get("applied"):
                # Someone changed this stream outside the plugin: adopt the
                # new level as the baseline instead of fighting them.
                saved = {
                    "identity": identity,
                    "original": list(volumes),
                    "applied": list(volumes),
                }

            target = [
                max(0, min(100, round(value * gain / 100)))
                for value in saved["original"]
            ]
            if volumes != target:
                _mix_set_volume(index, target)
            saved["applied"] = list(target)
            touched[index] = saved
            if key:
                baselines[key] = {
                    "original": list(saved["original"]),
                    "applied": list(target),
                }

        _MIX_STATE["active"] = active
        _mix_save_locked()
        return _mix_payload()


def audio_mix_restore() -> None:
    """Undo every attenuation this plugin applied and forget baselines."""
    with _MIX_LOCK:
        _mix_require_loaded()
        touched: Dict[str, Dict[str, Any]] = _MIX_STATE["touched"]
        try:
            inputs = json.loads(
                _pactl("--format=json", "list", "sink-inputs") or "[]"
            )
        except Exception:
            inputs = []
        by_index = {
            str(si.get("index")): si
            for si in inputs if isinstance(si, dict)
        }
        for index, saved in list(touched.items()):
            si = by_index.get(index)
            if si is not None:
                _mix_restore_stream(index, saved, _mix_volume_list(si))
        touched.clear()
        _MIX_STATE["baselines"].clear()
        _MIX_STATE["active"] = False
        _mix_save_locked()


def set_audio_mix(mix: int) -> dict:
    """Set the balance (0 = Spotify only, 100 = everything else only)."""
    try:
        value = max(0, min(100, int(mix)))
    except Exception:
        return get_audio_mix()
    with _MIX_LOCK:
        _MIX_STATE["mix"] = value
        _mix_save_locked()
    if value == MIX_NEUTRAL:
        audio_mix_restore()
        return get_audio_mix()
    return apply_audio_mix()


def reset_audio_mix() -> dict:
    return set_audio_mix(MIX_NEUTRAL)
