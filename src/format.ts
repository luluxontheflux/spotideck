import type { TrackArtist } from "./api";

/** m:ss, or h:mm:ss for long tracks/podcasts. */
export function formatTime(ms: number): string {
  if (!isFinite(ms) || ms < 0) {
    ms = 0;
  }
  const total = Math.floor(ms / 1000);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (n: number) => n.toString().padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}

/**
 * "A, B" for every credited artist, falling back to the single artist string
 * the player reports when the full track context is not available yet.
 */
export function artistsLabel(
  artists: TrackArtist[] | undefined,
  fallback = ""
): string {
  const names = (artists || []).map((a) => a.name).filter(Boolean);
  return names.length ? names.join(", ") : fallback;
}
