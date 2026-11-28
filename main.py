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
import asyncio
import threading

# Make the sibling module importable regardless of Decky's cwd.
sys.path.append(os.path.dirname(__file__))

import decky  # noqa: E402
import spotify_backend as sb  # noqa: E402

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
        self._signal_stop = threading.Event()
        self._signal_thread = None
        self._liked_task = None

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
            loop.call_soon_threadsafe(wake.put_nowait, bool(metadata))
        except Exception:
            pass

    def _kick(self):
        """Ask the poll loop for a fresh status without waiting for its tick."""
        loop, wake = self._loop, self._wake
        if loop is None or wake is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(wake.put_nowait, None)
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
            metadata = False
            try:
                value = await asyncio.wait_for(
                    self._wake.get(), timeout=POLL_INTERVAL
                )
                metadata = value is True
                # Coalesce bursts (skip spam, volume drag): one read is enough.
                while not self._wake.empty():
                    metadata = metadata or (self._wake.get_nowait() is True)
            except asyncio.TimeoutError:
                pass
            try:
                if metadata:
                    sb.invalidate_liked()
                status = await asyncio.to_thread(_status)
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
        self._wake = asyncio.Queue()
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

    async def _unload(self):
        decky.logger.info("[SpotiDeck] backend unloading (Spotify kept alive)")
        self._stop = True
        self._signal_stop.set()
        for task in (self._poll_task, self._startup_task, self._watch_task,
                     self._liked_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._liked_task = None
        if self._signal_thread is not None and self._signal_thread.is_alive():
            await asyncio.to_thread(self._signal_thread.join, 2.5)
        self._signal_thread = None
        self._loop = None
        self._wake = None
        if overlay is not None:
            try:
                await asyncio.to_thread(overlay.cleanup)
            except Exception:
                pass

    async def _uninstall(self):
        decky.logger.info("[SpotiDeck] plugin uninstalled")

    # ------------------------------------------------------------------ #
    # Methods exposed to the frontend
    # ------------------------------------------------------------------ #
    async def get_status(self):
        await self._ensure()
        return await asyncio.to_thread(_status)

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

    async def play_uri(self, uri: str):
        await self._ensure()
        return await asyncio.to_thread(sb.play_uri, uri)

    async def restart_spotify(self):
        """Stop then relaunch Spotify (recovery)."""
        await asyncio.to_thread(sb.quit_app)
        await asyncio.sleep(2)
        self._ready = False
        return await self._ensure()
