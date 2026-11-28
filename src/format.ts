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

/** "42 min" / "1 h 12" for albums, EPs and playlists. */
export function formatLong(ms: number): string {
  if (!isFinite(ms) || ms < 60000) {
    return "";
  }
  const m = Math.round(ms / 60000);
  if (m < 60) {
    return `${m} min`;
  }
  const h = Math.floor(m / 60);
  const r = m % 60;
  return r ? `${h} h ${r}` : `${h} h`;
}
