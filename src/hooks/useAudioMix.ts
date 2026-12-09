import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "../api";

const NEUTRAL = 50;
const DEBOUNCE_MS = 150;

/**
 * Game/Spotify balance. The slider moves immediately, the backend is told
 * after a short debounce so dragging does not spawn one `pactl` per step.
 */
export function useAudioMix() {
  const [mix, setMixState] = useState(NEUTRAL);
  const [active, setActive] = useState(false);
  const timer = useRef<number | null>(null);

  useEffect(() => {
    let alive = true;
    api
      .getMix()
      .then((state) => {
        if (!alive) return;
        if (typeof state?.mix === "number") {
          setMixState(state.mix);
        }
        setActive(!!state?.active);
      })
      .catch(() => {
        // Backend older than the frontend: keep the neutral slider.
      });
    return () => {
      alive = false;
      if (timer.current !== null) {
        window.clearTimeout(timer.current);
        timer.current = null;
      }
    };
  }, []);

  const setMix = useCallback((value: number) => {
    setMixState(value);
    if (timer.current !== null) {
      window.clearTimeout(timer.current);
    }
    timer.current = window.setTimeout(() => {
      timer.current = null;
      api
        .setMix(value)
        .then((state) => {
          if (typeof state?.active === "boolean") {
            setActive(state.active);
          }
        })
        .catch(() => {});
    }, DEBOUNCE_MS);
  }, []);

  return { mix, active, setMix };
}
