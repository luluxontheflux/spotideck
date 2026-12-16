"""
SpotiDeck - plugin backend entry point.

Runs as the `deck` user (no "root" flag in plugin.json). Talks to the Spotify
Flatpak over MPRIS via spotify_backend.py. Spotify's PropertiesChanged signals
push track/state changes instantly; a 1 s poll covers Position and Volume.

Closing the QAM / unloading the plugin never kills Spotify.
"""

import os
import sys
import time
import json
import re
import base64
import shutil
import socket
import struct
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import asyncio
import threading
import faulthandler
import signal

# Make the sibling module importable regardless of Decky's cwd.
sys.path.append(os.path.dirname(__file__))

# Debug aid: `kill -USR1 <pid>` dumps every thread's Python stack to the Decky
# journal. Handy when the event loop looks wedged; it never stops the plugin.
try:
    faulthandler.register(signal.SIGUSR1, all_threads=True)
except Exception:
    pass

import decky  # noqa: E402
import spotify_backend as sb  # noqa: E402
import updater  # noqa: E402

# The floating overlay module is kept only to clean up leftovers from older
# builds (gamescope atoms, reparented Spotify window). It is no longer shown:
# browsing and playback all happen in the QAM.
try:
    import spotify_overlay as overlay  # noqa: E402
except Exception as _overlay_error:  # pragma: no cover - best effort
    overlay = None
    decky.logger.warning(f"[SpotiDeck] overlay cleanup unavailable: {_overlay_error!r}")

POLL_INTERVAL = 1.0


def _status() -> dict:
    """MPRIS status + Liked Songs (never blocks on the CDP heart read)."""
    status = sb.get_status()
    try:
        ctx = sb.get_track_context(status.get("trackId", ""))
        status["albumUri"] = ctx.get("album", "")
        status["artists"] = ctx.get("artists", [])
        status["artistImg"] = ctx.get("artistImg", "")
    except Exception:
        status["albumUri"] = ""
        status["artists"] = []
        status["artistImg"] = ""
    try:
        liked, can_like, pending = sb.get_liked_fast(
            sb.track_key(status.get("trackId", ""))
        )
        status["liked"] = liked
        status["canLike"] = can_like
        status["likedPending"] = pending
    except Exception:
        status["liked"] = None
        status["canLike"] = False
        status["likedPending"] = False
    return status


class Plugin:
    def __init__(self):
        self._stop = False
        self._ready = False
        self._lock = asyncio.Lock()
        self._poll_task = None
        self._startup_task = None
        self._watch_task = None
        self._last_playing = False
        self._missing = 0
        self._relaunch_at = 0.0
        # Instant updates: the D-Bus watcher thread wakes the poll loop.
        self._loop = None
        self._wake = None
        # Metadata changes are tracked separately so a burst of wakeups
        # coalesces into one status read (and one liked-cache invalidation).
        self._meta = threading.Event()
        self._signal_stop = threading.Event()
        self._signal_thread = None
        self._liked_task = None
        self._mix_task = None

    # ------------------------------------------------------------------ #
    # Startup / lifecycle
    # ------------------------------------------------------------------ #
    async def _ensure(self) -> bool:
        async with self._lock:
            if self._ready and sb.mpris_available():
                return True
            ok = await asyncio.to_thread(sb.ensure_running)
            self._ready = ok
            return ok

    def _on_change(self, metadata: bool = False):
        """Called from the watcher thread: wake the status poll now."""
        loop, wake = self._loop, self._wake
        if loop is None or wake is None or loop.is_closed():
            return
        try:
            if metadata:
                self._meta.set()
            loop.call_soon_threadsafe(wake.set)
        except Exception:
            pass

    def _kick(self):
        """Ask the poll loop for a fresh status without waiting for its tick."""
        loop, wake = self._loop, self._wake
        if loop is None or wake is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(wake.set)
        except Exception:
            pass

    async def _startup(self):
        try:
            decky.logger.info("[SpotiDeck] ensuring Spotify is running…")
            ok = await asyncio.to_thread(sb.ensure_running)
            self._ready = ok
            if ok:
                decky.logger.info("[SpotiDeck] Spotify ready")
            else:
                decky.logger.warning(
                    "[SpotiDeck] Spotify not reachable (flatpak missing or "
                    "MPRIS timeout)"
                )
        except Exception as e:
            decky.logger.error(f"[SpotiDeck] startup error: {e!r}")

    async def _poll_loop(self):
        while not self._stop:
            try:
                await asyncio.wait_for(
                    self._wake.wait(), timeout=POLL_INTERVAL
                )
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            metadata = self._meta.is_set()
            if metadata:
                self._meta.clear()
            try:
                status = await asyncio.to_thread(_status)
                if metadata:
                    # Same-track signals (seek, like, volume) must not blink
                    # the heart off; only a real track change clears it.
                    sb.invalidate_liked(status.get("trackId", ""))
                    # A new track also refreshes the queue cache (next/prev).
                    sb.refresh_context(status.get("trackId", ""))
                if status.get("connected"):
                    self._last_playing = bool(status.get("playing"))
                if status.pop("likedPending", False):
                    self._schedule_liked_refresh()
                await decky.emit("spotify_update", status)
            except Exception as e:
                decky.logger.error(f"[SpotiDeck] poll error: {e!r}")

    def _schedule_liked_refresh(self):
        """Push the heart once the background CDP read has caught up."""
        if self._liked_task is not None and not self._liked_task.done():
            return

        async def refresh():
            await asyncio.sleep(0.25)
            self._kick()

        try:
            self._liked_task = asyncio.create_task(refresh())
        except Exception:
            self._liked_task = None

    async def _watch_loop(self):
        """Recover Spotify after a crash or a Gaming <-> Desktop switch.

        A session switch tears down the X server Spotify is attached to, so the
        process dies with it. In Gaming Mode we relaunch it on the new display
        and resume playback; Desktop Mode is left alone (the user drives
        Spotify there, we must not pop its window back).
        """
        while not self._stop:
            await asyncio.sleep(3.0)
            try:
                if not self._ready or await asyncio.to_thread(
                    sb.in_desktop_mode
                ):
                    self._missing = 0
                    continue
                if await asyncio.to_thread(sb.is_running):
                    self._missing = 0
                    continue
                self._missing += 1
                if self._missing < 2:
                    continue
                now = time.monotonic()
                if now < self._relaunch_at:
                    continue
                self._relaunch_at = now + 20.0
                self._missing = 0
                decky.logger.info(
                    "[SpotiDeck] Spotify disappeared, relaunching on the "
                    "active display"
                )
                ok = await self._ensure()
                if ok and self._last_playing:
                    await asyncio.to_thread(sb.play)
            except Exception as e:
                decky.logger.warning(f"[SpotiDeck] watch error: {e!r}")

    async def _main(self):
        self._stop = False
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._meta.clear()
        # The track context thread wakes the poll as soon as the artist list
        # (then the avatar) lands, instead of waiting for the next tick.
        sb.set_context_ready_callback(self._kick)
        decky.logger.info("[SpotiDeck] backend starting")
        # A previous run may have left the overlay atoms / dim layer behind
        # (plugin reload, crash, or a switch back to Desktop Mode).
        if overlay is not None:
            try:
                await asyncio.to_thread(overlay.cleanup)
            except Exception as e:
                decky.logger.warning(f"[SpotiDeck] overlay cleanup: {e!r}")
        # Instant skips: Spotify's MPRIS signals wake the poll.
        self._signal_stop.clear()
        self._signal_thread = threading.Thread(
            target=sb.watch_player_signals,
            args=(self._on_change, self._signal_stop),
            name="spotideck-signals",
            daemon=True,
        )
        self._signal_thread.start()
        self._startup_task = asyncio.create_task(self._startup())
        self._poll_task = asyncio.create_task(self._poll_loop())
        self._watch_task = asyncio.create_task(self._watch_loop())
        # Audio balance: restore the persisted level and follow PipeWire so a
        # game started after the slider moved is caught immediately.
        await asyncio.to_thread(
            sb.audio_mix_load,
            getattr(decky, "DECKY_PLUGIN_SETTINGS_DIR", "") or "",
        )
        self._mix_task = asyncio.create_task(self._mix_watch())

    async def _mix_watch(self):
        """Keep PipeWire stream volumes in sync with the balance slider.

        `pactl subscribe` reacts as soon as a new stream appears (a game
        launched after the slider moved) or an existing one changes; the 4 s
        timeout is a cheap fallback reconcile.
        """
        if shutil.which("pactl") is None:
            decky.logger.warning(
                "[SpotiDeck] pactl not found; audio balance disabled"
            )
            return
        while not self._stop:
            if not await asyncio.to_thread(sb.audio_mix_wanted):
                await asyncio.sleep(2)
                continue
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    "pactl", "subscribe",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                    env=sb._user_env(),
                )
                while (not self._stop
                       and await asyncio.to_thread(sb.audio_mix_wanted)):
                    try:
                        line = await asyncio.wait_for(
                            proc.stdout.readline(), timeout=4
                        )
                    except asyncio.TimeoutError:
                        await asyncio.to_thread(sb.apply_audio_mix)
                        continue
                    if not line:
                        break
                    if b"sink-input" in line and (
                        b"'new'" in line or b"'change'" in line
                    ):
                        await asyncio.to_thread(sb.apply_audio_mix)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                decky.logger.warning(
                    f"[SpotiDeck] audio balance watcher: {e!r}"
                )
            finally:
                if proc is not None and proc.returncode is None:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    try:
                        await proc.wait()
                    except Exception:
                        pass
            await asyncio.sleep(2)

    async def _unload(self):
        decky.logger.info("[SpotiDeck] backend unloading (Spotify kept alive)")
        self._stop = True
        self._signal_stop.set()
        for task in (self._poll_task, self._startup_task, self._watch_task,
                     self._liked_task, self._mix_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._liked_task = None
        self._mix_task = None
        # Drop any sleep-timer thread so it cannot pause a later session.
        try:
            sb.sleep_timer("off")
        except Exception:
            pass
        # Never leave the game/Discord quieter after the plugin goes away.
        try:
            await asyncio.wait_for(
                asyncio.to_thread(sb.audio_mix_restore), timeout=2.0
            )
        except Exception:
            pass
        # Decky kills a plugin that takes more than 5 s to unload. Keep this
        # path short: a to_thread call cannot be cancelled, so bound both the
        # watcher join and the legacy overlay cleanup.
        if self._signal_thread is not None and self._signal_thread.is_alive():
            await asyncio.to_thread(self._signal_thread.join, 1.0)
        self._signal_thread = None
        self._loop = None
        self._wake = None
        self._meta.clear()
        sb.set_context_ready_callback(None)
        if overlay is not None:
            try:
                await asyncio.wait_for(
                    asyncio.to_thread(overlay.cleanup), timeout=1.5
                )
            except Exception:
                pass

    async def _uninstall(self):
        decky.logger.info("[SpotiDeck] plugin uninstalled")

    # ------------------------------------------------------------------ #
    # Methods exposed to the frontend
    # ------------------------------------------------------------------ #
    async def get_status(self):
        # Never block the UI on `_ensure`: `_startup` already brings Spotify
        # up in the background, and a slow/hung ensure would leave the QAM
        # spinning on "Connecting to Spotify…" forever. Reading MPRIS directly
        # is quick and returns connected=true as soon as Spotify is ready.
        return await asyncio.to_thread(_status)

    async def get_locale(self):
        # No _ensure here: this is called while the UI boots, and Spotify may
        # still be starting. It simply falls back to English for now.
        return await asyncio.to_thread(sb.get_locale)

    async def play(self):
        await self._ensure()
        ok = await asyncio.to_thread(sb.play)
        self._kick()
        return ok

    async def pause(self):
        await self._ensure()
        ok = await asyncio.to_thread(sb.pause)
        self._kick()
        return ok

    async def next(self):
        await self._ensure()
        ok = await asyncio.to_thread(sb.next_track)
        self._kick()
        return ok

    async def previous(self):
        await self._ensure()
        ok = await asyncio.to_thread(sb.previous_track)
        self._kick()
        return ok

    async def set_volume(self, volume: float):
        await self._ensure()
        return await asyncio.to_thread(sb.set_volume, volume)

    async def get_mix(self):
        """Current game/Spotify balance (system audio, pactl)."""
        return await asyncio.to_thread(sb.get_audio_mix)

    async def set_mix(self, mix: int):
        return await asyncio.to_thread(sb.set_audio_mix, mix)

    async def reset_mix(self):
        return await asyncio.to_thread(sb.reset_audio_mix)

    async def seek(self, position_ms: int):
        await self._ensure()
        ok = await asyncio.to_thread(sb.seek, position_ms)
        self._kick()
        return ok

    async def toggle_shuffle(self):
        await self._ensure()
        return await asyncio.to_thread(sb.toggle_shuffle)

    async def toggle_like(self):
        """Add/remove the current track from Liked Songs (real Spotify state)."""
        await self._ensure()
        return await asyncio.to_thread(sb.toggle_like)

    async def context_menu(self, uri: str, context: str = ""):
        """Right-click menu entries for a track / album / artist / playlist."""
        await self._ensure()
        res = await asyncio.to_thread(sb.context_menu, uri, context)
        self._log_browse("context_menu", res, f" {uri}")
        return res

    async def context_menu_action(self, action: str, uri: str, context: str = ""):
        """Run one entry returned by context_menu()."""
        await self._ensure()
        res = await asyncio.to_thread(sb.context_action, action, uri, context)
        self._log_browse("context_action", res, f" {action} {uri}")
        return res

    async def sleep_timer(self, choice):
        """Set/cancel Spotify's sleep timer (\"off\", \"track\" or minutes)."""
        await self._ensure()
        return await asyncio.to_thread(sb.sleep_timer, choice)

    async def sleep_timer_status(self):
        return await asyncio.to_thread(sb.sleep_timer_status)

    async def open_url(self, url: str):
        """Open a share/report link in the desktop browser."""
        return await asyncio.to_thread(sb.open_url, url)

    async def get_upcoming(self, limit: int = 4):
        """Next queue tracks, so the frontend can preload their covers."""
        return await asyncio.to_thread(sb.get_upcoming, limit)

    # Browse (QAM search UI). All of it goes through the Spotify client's own
    # authenticated GraphQL / platform APIs via Spicetify.
    @staticmethod
    def _log_browse(name: str, res, detail: str = ""):
        """One log line per browse call: that is what made the empty-search
        report diagnosable (backend was fine, the UI lost the result)."""
        if not isinstance(res, dict):
            decky.logger.warning(f"[SpotiDeck] {name}{detail} -> invalid")
            return
        if res.get("error"):
            decky.logger.warning(
                f"[SpotiDeck] {name}{detail} -> error {res['error']}"
            )
            return
        counts = {k: len(v) for k, v in res.items() if isinstance(v, list)}
        decky.logger.info(f"[SpotiDeck] {name}{detail} -> {counts}")

    async def browse_search(self, query: str):
        await self._ensure()
        res = await asyncio.to_thread(sb.search, query)
        self._log_browse("browse_search", res, f" {query!r}")
        return res

    async def browse_artist(self, artist_id: str):
        await self._ensure()
        res = await asyncio.to_thread(sb.artist, artist_id)
        self._log_browse("browse_artist", res, f" {artist_id}")
        return res

    async def browse_album(self, album_id: str):
        await self._ensure()
        res = await asyncio.to_thread(sb.album, album_id)
        self._log_browse("browse_album", res, f" {album_id}")
        return res

    async def browse_playlist(self, playlist_id: str):
        await self._ensure()
        res = await asyncio.to_thread(sb.playlist, playlist_id)
        self._log_browse("browse_playlist", res, f" {playlist_id}")
        return res

    async def browse_library(self):
        await self._ensure()
        res = await asyncio.to_thread(sb.library)
        self._log_browse("browse_library", res)
        return res

    async def browse_liked(self):
        await self._ensure()
        res = await asyncio.to_thread(sb.liked_tracks)
        self._log_browse("browse_liked", res)
        return res

    async def browse_recent(self):
        await self._ensure()
        res = await asyncio.to_thread(sb.recent)
        self._log_browse("browse_recent", res)
        return res

    # "Add to playlist" picker: list playlists + membership, append a track,
    # or create a playlist and put the current track in it.
    async def playlist_picker(self, track_id: str):
        await self._ensure()
        res = await asyncio.to_thread(sb.playlist_picker, track_id)
        self._log_browse("playlist_picker", res, f" {track_id!r}")
        return res

    async def playlist_add(self, track_id: str, playlist_uri: str):
        await self._ensure()
        res = await asyncio.to_thread(sb.playlist_add, track_id, playlist_uri)
        decky.logger.info(
            f"[SpotiDeck] playlist_add {playlist_uri} -> "
            f"{'ok' if res.get('ok') else res.get('error')}"
        )
        return res

    async def playlist_remove(self, track_id: str, playlist_uri: str):
        await self._ensure()
        res = await asyncio.to_thread(sb.playlist_remove, track_id, playlist_uri)
        decky.logger.info(
            f"[SpotiDeck] playlist_remove {playlist_uri} -> "
            f"{'ok' if res.get('ok') else res.get('error')}"
        )
        return res

    async def playlist_create(self, name: str, track_id: str):
        await self._ensure()
        res = await asyncio.to_thread(sb.playlist_create, name, track_id)
        decky.logger.info(
            f"[SpotiDeck] playlist_create -> "
            f"{'ok' if res.get('playlist') else res.get('error')}"
        )
        return res

    async def play_uri(self, uri: str):
        await self._ensure()
        return await asyncio.to_thread(sb.play_uri, uri)

    async def restart_spotify(self):
        """Stop then relaunch Spotify (recovery)."""
        await asyncio.to_thread(sb.quit_app)
        await asyncio.sleep(2)
        self._ready = False
        return await self._ensure()

    # ------------------------------------------------------------------ #
    # GitHub updates
    # ------------------------------------------------------------------ #
    async def check_update(self, force: bool = False):
        """Latest GitHub release vs the installed version (cached 1 h)."""
        return await updater.check(force)

    async def apply_update(self, url: str):
        """Download and unpack a release over the plugin directory."""
        return await updater.apply(url)

    async def get_auto_update(self):
        """Should the frontend install new releases without asking?"""
        return {"enabled": await asyncio.to_thread(updater.get_auto_update)}

    async def set_auto_update(self, enabled: bool):
        """Persist the automatic-update choice (survives reinstalls)."""
        ok = await asyncio.to_thread(updater.set_auto_update, bool(enabled))
        return {"ok": ok, "enabled": bool(enabled)}

    async def get_version(self):
        return updater.get_current_version()
