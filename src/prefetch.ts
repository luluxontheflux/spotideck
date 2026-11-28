import { getUpcoming } from "./api";

/**
 * Warms the browser cache for the next covers so a skip shows the new art
 * immediately instead of waiting for i.scdn.co. Fire-and-forget: a failure
 * (Spotify closed, no CDP) simply means the next skip loads the cover the
 * normal way.
 */

const WARM_COUNT = 5;
const warmed = new Set<string>();

let running = false;
let queued = false;

function warm(url: string): void {
  if (!url || warmed.has(url)) return;
  warmed.add(url);
  try {
    const img = new Image();
    img.decoding = "async";
    img.src = url;
  } catch {
    warmed.delete(url);
  }
}

export function prefetchUpcoming(limit = WARM_COUNT): void {
  if (running) {
    queued = true;
    return;
  }
  running = true;
  getUpcoming(limit)
    .then((items) => {
      for (const item of items) warm(item.artUrl);
    })
    .catch(() => {
      /* prefetch is best effort */
    })
    .finally(() => {
      running = false;
      if (queued) {
        queued = false;
        prefetchUpcoming(limit);
      }
    });
}
