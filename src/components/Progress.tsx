import { FC, useCallback, useEffect, useRef, useState } from "react";
import { SliderField } from "@decky/ui";
import { formatTime } from "../format";
import { progressBlock, timeRow, timeTotal } from "../styles";

// Seek after the user stops moving the bar, so holding the D-pad does not send
// one request per step.
const COMMIT_DELAY = 450;

interface Props {
  position: number;
  duration: number;
  trackId?: string;
  onSeek?: (ms: number) => void;
}

/**
 * Progress bar built on the same `SliderField` as the volume control, so the
 * gamepad drives it exactly the same way (focus with up/down, left/right to
 * move, 5 s per step). The played part keeps the red/orange gradient and the
 * knob stays white. Elapsed on the left, total in the middle, remaining on the
 * right.
 */
export const Progress: FC<Props> = ({
  position,
  duration,
  trackId,
  onSeek,
}) => {
  const [scrub, setScrub] = useState<number | null>(null);
  const scrubRef = useRef<number | null>(null);
  const timerRef = useRef(0);
  const onSeekRef = useRef(onSeek);
  onSeekRef.current = onSeek;

  const commit = useCallback(() => {
    window.clearTimeout(timerRef.current);
    const value = scrubRef.current;
    if (value === null) {
      return;
    }
    scrubRef.current = null;
    setScrub(null);
    onSeekRef.current?.(value);
  }, []);

  // New track: drop a pending scrub so it cannot seek the next song.
  useEffect(() => {
    window.clearTimeout(timerRef.current);
    scrubRef.current = null;
    setScrub(null);
  }, [trackId]);

  // QAM closed while scrubbing: apply the last position anyway.
  useEffect(
    () => () => {
      window.clearTimeout(timerRef.current);
      const value = scrubRef.current;
      scrubRef.current = null;
      if (value !== null) {
        onSeekRef.current?.(value);
      }
    },
    []
  );

  const onChange = (value: number) => {
    scrubRef.current = value;
    setScrub(value);
    window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(commit, COMMIT_DELAY);
  };

  const total = duration > 0 ? duration : 1;
  const shown = Math.max(0, Math.min(total, scrub ?? position));
  const elapsed = formatTime(shown);
  const remaining = duration > 0 ? `-${formatTime(Math.max(0, duration - shown))}` : "";

  return (
    <div style={progressBlock}>
      {/* SliderField reserves 10 px below the track: drop it so the times hug
          the bar. */}
      <style>{`
        .spotideck-seek {
          padding-bottom: 0 !important;
        }
      `}</style>
      <SliderField
        className="spotideck-seek"
        value={shown}
        min={0}
        max={total}
        step={5000}
        showValue={false}
        bottomSeparator="none"
        highlightOnFocus
        onChange={onChange}
      />
      <div style={{ ...timeRow, marginTop: "4px" }}>
        <span style={{ textAlign: "left" }}>{elapsed}</span>
        <span style={timeTotal}>{duration > 0 ? formatTime(duration) : ""}</span>
        <span style={{ textAlign: "right" }}>{remaining}</span>
      </div>
    </div>
  );
};
