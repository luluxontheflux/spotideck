import { useCallback, useEffect, useRef, useState } from "react";
import { addEventListener, removeEventListener } from "@decky/api";
import * as api from "../api";
import { EMPTY_STATUS, SpotifyStatus } from "../api";

interface UseSpotifyResult {
  status: SpotifyStatus;
  position: number; // interpolated ms
  refresh: () => Promise<void>;
  restart: () => Promise<void>;
  backendDown: boolean;
  stalled: boolean;
  controls: {
    toggle: () => Promise<void>;
    next: () => Promise<void>;
    previous: () => Promise<void>;
    toggleLike: () => Promise<void>;
    toggleShuffle: () => Promise<void>;
    setVolume: (v: number) => Promise<void>;
    seek: (ms: number) => Promise<void>;
  };
}

// Decky callables have no timeout of their own. If the backend event loop is
// stuck, the promise never settles and the QAM would spin forever. Bound every
// call so the UI can show a recovery action instead.
const CALL_TIMEOUT = 6000;

function withTimeout<T>(promise: Promise<T>, ms: number): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const id = setTimeout(() => reject(new Error("timeout")), ms);
    promise.then(
      (value) => {
        clearTimeout(id);
        resolve(value);
      },
      (err) => {
        clearTimeout(id);
        reject(err);
      }
    );
  });
}

export function useSpotify(): UseSpotifyResult {
  const [status, setStatus] = useState<SpotifyStatus>(EMPTY_STATUS);
  const [position, setPosition] = useState(0);
  const [backendDown, setBackendDown] = useState(false);
  const [stalled, setStalled] = useState(false);
  const [stallToken, setStallToken] = useState(0);

  const baselinePos = useRef(0);
  const baselineTs = useRef(0);
  const rateRef = useRef(1);
  const playingRef = useRef(false);
  const durationRef = useRef(0);
  const shuffleRef = useRef(false);

  const applyStatus = useCallback((s: SpotifyStatus) => {
    setStatus((prev) => {
      // Same track + transient unknown heart (a CDP read is in flight, or a
      // seek/volume signal cleared the cache): keep the value on screen
      // instead of making the like button vanish for a moment.
      if (
        prev.trackId &&
        prev.trackId === s.trackId &&
        s.liked === null &&
        prev.liked !== null
      ) {
        return { ...s, liked: prev.liked, canLike: prev.canLike };
      }
      return s;
    });
    setBackendDown(false);
    baselinePos.current = s.position;
    baselineTs.current = Date.now();
    rateRef.current = s.rate || 1;
    playingRef.current = s.playing;
    durationRef.current = s.duration;
    shuffleRef.current = s.shuffle;
    setPosition(s.position);
  }, []);

  const refresh = useCallback(async () => {
    try {
      const s = await withTimeout(api.getStatus(), CALL_TIMEOUT);
      applyStatus(s);
    } catch (e) {
      console.error("[SpotiDeck] get_status failed", e);
      setBackendDown(true);
    }
  }, [applyStatus]);

  const restart = useCallback(async () => {
    setStalled(false);
    setStallToken((t) => t + 1);
    try {
      await withTimeout(api.restartSpotify(), 35000);
    } catch (e) {
      console.error("[SpotiDeck] restart_spotify failed", e);
      setBackendDown(true);
    }
    await refresh();
  }, [refresh]);

  // If Spotify still is not connected after a while, stop showing a spinner
  // forever and offer a recovery action instead.
  useEffect(() => {
    if (status.connected) {
      setStalled(false);
      return;
    }
    const id = setTimeout(() => setStalled(true), 20000);
    return () => clearTimeout(id);
  }, [status.connected, stallToken]);

  // While disconnected, retry the backend on a slow loop. A missed push event
  // (plugin reload, backend restart) should not leave the QAM stuck on the
  // connection screen until it is closed and reopened.
  useEffect(() => {
    if (status.connected) {
      return;
    }
    let busy = false;
    const id = setInterval(() => {
      if (busy) {
        return;
      }
      busy = true;
      refresh().finally(() => {
        busy = false;
      });
    }, 2500);
    return () => clearInterval(id);
  }, [status.connected, refresh]);

  // Safety net while connected: the backend pushes every second, but if one
  // is missed (plugin reload, QAM page that did not receive the event) the
  // title/artist/cover would stay frozen on the previous track. A slow poll
  // keeps the panel correct without adding noticeable load.
  useEffect(() => {
    if (!status.connected) {
      return;
    }
    let busy = false;
    const id = setInterval(() => {
      if (busy) {
        return;
      }
      busy = true;
      refresh().finally(() => {
        busy = false;
      });
    }, 3000);
    return () => clearInterval(id);
  }, [status.connected, refresh]);

  // Subscribe to backend pushes + initial fetch
  useEffect(() => {
    const listener = addEventListener<[SpotifyStatus]>("spotify_update", (s) => {
      applyStatus(s);
    });
    refresh();
    return () => {
      removeEventListener("spotify_update", listener);
    };
  }, [applyStatus, refresh]);

  // Smooth interpolation between server updates
  useEffect(() => {
    let raf = 0;
    const tick = () => {
      if (playingRef.current && durationRef.current > 0) {
        const elapsed = Date.now() - baselineTs.current;
        const pos = Math.min(
          durationRef.current,
          baselinePos.current + elapsed * rateRef.current
        );
        setPosition(Math.max(0, Math.floor(pos)));
      }
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);

  const controls = {
    toggle: useCallback(async () => {
      // optimistic flip, backend push will confirm
      setStatus((prev) => ({ ...prev, playing: !prev.playing }));
      playingRef.current = !playingRef.current;
      baselinePos.current = position;
      baselineTs.current = Date.now();
      try {
        if (playingRef.current) await api.play();
        else await api.pause();
      } catch (e) {
        console.error(e);
      }
    }, [position]),

    next: useCallback(async () => {
      try {
        await api.nextTrack();
      } catch (e) {
        console.error(e);
      }
      setTimeout(refresh, 400);
    }, [refresh]),

    previous: useCallback(async () => {
      try {
        await api.previousTrack();
      } catch (e) {
        console.error(e);
      }
      setTimeout(refresh, 400);
    }, [refresh]),

    toggleLike: useCallback(async () => {
      // optimistic heart; the backend keeps the value until Spotify's own
      // metadata catches up (~300 ms), so the 1 s poll cannot flicker.
      setStatus((prev) =>
        prev.liked === null ? prev : { ...prev, liked: !prev.liked }
      );
      try {
        const value = await api.toggleLike();
        if (typeof value === "boolean") {
          setStatus((prev) => ({ ...prev, liked: value }));
        }
      } catch (e) {
        console.error(e);
      }
      setTimeout(refresh, 800);
    }, [refresh]),

    toggleShuffle: useCallback(async () => {
      // Spotify can refuse shuffle (radio / autoplay contexts). Keep the
      // previous value and restore it when the backend reports no new state,
      // instead of leaving the button lying for half a second.
      const before = shuffleRef.current;
      const target = !before;
      shuffleRef.current = target;
      setStatus((prev) => ({ ...prev, shuffle: target }));
      try {
        const value = await api.toggleShuffle();
        const next = typeof value === "boolean" ? value : before;
        shuffleRef.current = next;
        setStatus((prev) => ({ ...prev, shuffle: next }));
      } catch (e) {
        shuffleRef.current = before;
        setStatus((prev) => ({ ...prev, shuffle: before }));
        console.error(e);
      }
      setTimeout(refresh, 500);
    }, [refresh]),

    seek: useCallback(async (ms: number) => {
      const total = durationRef.current;
      const clamped = Math.max(0, total > 0 ? Math.min(total, ms) : ms);
      // Move the local timeline right away; the 1 s poll confirms it and the
      // interpolation continues from there.
      baselinePos.current = clamped;
      baselineTs.current = Date.now();
      setPosition(clamped);
      try {
        await api.seek(clamped);
      } catch (e) {
        console.error(e);
      }
      setTimeout(refresh, 700);
    }, [refresh]),

    setVolume: useCallback(async (v: number) => {
      setStatus((prev) => ({ ...prev, volume: v }));
      try {
        await api.setVolume(v);
      } catch (e) {
        console.error(e);
      }
    }, []),
  };

  return { status, position, refresh, restart, backendDown, stalled, controls };
}
