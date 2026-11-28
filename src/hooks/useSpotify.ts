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

  const applyStatus = useCallback((s: SpotifyStatus) => {
    setStatus(s);
    setBackendDown(false);
    baselinePos.current = s.position;
    baselineTs.current = Date.now();
    rateRef.current = s.rate || 1;
    playingRef.current = s.playing;
    durationRef.current = s.duration;
    setPosition(s.position);
  }, []);

  const refresh = useCallback(async () => {
    try {
      const s = await api.getStatus();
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
      await api.restartSpotify();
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
      setStatus((prev) => ({ ...prev, shuffle: !prev.shuffle }));
      try {
        const value = await api.toggleShuffle();
        if (typeof value === "boolean") {
          setStatus((prev) => ({ ...prev, shuffle: value }));
        }
      } catch (e) {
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
