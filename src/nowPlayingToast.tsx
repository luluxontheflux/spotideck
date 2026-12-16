import {
  addEventListener,
  removeEventListener,
  toaster,
  type ToastData,
  type ToastNotification,
} from "@decky/api";
import { ErrorBoundary, callOriginal, replacePatch } from "@decky/ui";
import {
  createElement,
  useEffect,
  useRef,
  useSyncExternalStore,
  type CSSProperties,
  type FC,
} from "react";
import type { SpotifyStatus } from "./api";
import { artistsLabel } from "./format";
import { prefetchUpcoming } from "./prefetch";

/** What the toast shows: the track that just started. */
export interface NowPlayingTrack {
  trackId: string;
  title: string;
  artist: string;
  album: string;
  artUrl: string;
}

/** Decky's toaster keeps unknown fields on the notification data. */
interface NowPlayingToastData extends ToastData {
  spotideckNowPlaying?: NowPlayingTrack;
}

interface ToastRenderProps {
  /** 1 = gamepad popup, 2 = desktop popup, 3 = Quick Access tray. */
  location?: number;
  group?: { notifications?: Array<{ data?: NowPlayingToastData }> };
  /** Removes this toast from Steam's active list (skips its remaining time). */
  onDismiss?: () => void;
}

interface ToastHost {
  __TOASTER_INSTANCE?: { toastPatch?: { object?: { component?: unknown } } };
  /** Steam's notification store (the toast sound goes through it). */
  NotificationStore?: {
    PlayNotificationSound?: (notification: unknown) => void;
    /** Toasts pushed but not displayed yet (still waiting their turn). */
    m_rgNotificationToasts?: Array<{ data?: NowPlayingToastData }>;
  };
  /** Survives a second evaluation of this module during a plugin reload. */
  __spotideckToastCleanup?: () => void;
  __spotideckSoundCleanup?: () => void;
}

// Long enough to read the three lines, short enough not to linger.
const TOAST_MS = 4500;
const TRAY_MS = TOAST_MS + 400;

// Rapid prev/next settles first: one popup for the final track instead of a
// queue of stale ones that Steam shows one after the other for seconds.
const SETTLE_MS = 150;
// MPRIS only exposes the first artist. The backend prefetches the queue, so
// the full list is normally already there; when it is not (first track, CDP
// slow), hold the toast briefly so it still names every artist from its first
// frame instead of showing the main one and correcting itself.
const ARTIST_WAIT_MS = 400;
// Length of the exit fade, and how long a toast is pushed with. The pushed
// duration is deliberately huge: Steam must never remove the popup on its own
// while prev/next are spamming. The component closes it itself (see below).
const EXIT_MS = 300;
const HOLD_MS = 60000;
let pendingTrack: NowPlayingTrack | null = null;
let pendingTimer: ReturnType<typeof setTimeout> | undefined;
let lastToast: ToastNotification | null = null;
let lastData: NowPlayingToastData | null = null;
// Dismiss callback of the card Steam is showing right now. The component calls
// it when its own hold timer elapses; it is never called on a track change.
let dismissVisible: (() => void) | null = null;
// True during the few ms between "close for real" and the card unmounting.
let closing = false;

// Content of the card currently on screen. The mounted component subscribes
// to this store, so a track change updates the same card in place: no close,
// no re-open, no fade.
interface LiveState {
  track: NowPlayingTrack | null;
  leaving: boolean;
  /** Bumped on every skip, even when the debounce holds the content back. */
  activity: number;
}
let liveState: LiveState = { track: null, leaving: false, activity: 0 };
const liveListeners = new Set<() => void>();

function getLiveState(): LiveState {
  return liveState;
}

function subscribeLive(listener: () => void): () => void {
  liveListeners.add(listener);
  return () => {
    liveListeners.delete(listener);
  };
}

function notifyLive(): void {
  for (const listener of liveListeners) listener();
}

/** New content for the card: this also cancels a fade already in progress. */
function setLiveTrack(track: NowPlayingTrack): void {
  liveState = { track, leaving: false, activity: liveState.activity + 1 };
  notifyLive();
}

/**
 * Keeps the card alive without changing its content. Called on every prev/next
 * so the hold timer restarts even while the 150 ms debounce delays the update.
 */
function touchLive(): void {
  liveState = {
    track: liveState.track,
    leaving: false,
    activity: liveState.activity + 1,
  };
  notifyLive();
}

function setLiveLeaving(leaving: boolean): void {
  if (liveState.leaving === leaving) return;
  liveState = { ...liveState, leaving };
  notifyLive();
}

const CSS = `
  .sd-toast {
    position: absolute !important;
    left: 6px;
    right: 6px;
    top: 50%;
    translate: 0 -50%;
    margin: 0;
    font-family: "Motiva Sans", "Segoe UI", Arial, sans-serif;
    -webkit-font-smoothing: antialiased;
    /* Only the entrance here. The exit is triggered by the component when its
       hold timer elapses, so a prev/next burst never fades the card out. */
    animation: sd-in 260ms cubic-bezier(0.2, 0.8, 0.2, 1) both;
  }

  .sd-toast.sd-leaving {
    animation: sd-out 300ms ease-in forwards !important;
  }

  .sd-card {
    position: relative;
    display: flex;
    align-items: center;
    gap: 11px;
    width: 100%;
    min-height: 68px;
    padding: 8px 12px 8px 8px;
    box-sizing: border-box;
    overflow: hidden;
    /* Hairline light outline, with a dark outer ring so the card still reads
       against a bright game or menu behind it. */
    border: 1px solid rgba(255, 255, 255, 0.2);
    border-radius: 10px;
    background:
      linear-gradient(
        150deg,
        rgba(255, 255, 255, 0.12),
        rgba(255, 255, 255, 0.04) 42%,
        rgba(255, 255, 255, 0) 72%
      ),
      rgba(13, 13, 16, 0.72);
    box-shadow:
      0 10px 28px rgba(0, 0, 0, 0.5),
      0 2px 6px rgba(0, 0, 0, 0.35),
      0 0 0 1px rgba(0, 0, 0, 0.32),
      inset 0 1px 0 rgba(255, 255, 255, 0.12);
    backdrop-filter: blur(20px) saturate(150%);
    -webkit-backdrop-filter: blur(20px) saturate(150%);
    color: #fff;
  }

  /* Blurred cover behind the text instead of a flat grey card. The image is
     over-scaled and the card clips it, so the blur never shows a hard edge. */
  .sd-card::before {
    content: "";
    position: absolute;
    inset: -12px;
    background-image: var(--sd-cover, none);
    background-size: cover;
    background-position: center;
    filter: blur(8px) saturate(145%) brightness(0.82);
    opacity: 0.92;
    z-index: 0;
    pointer-events: none;
  }
  /* Dark wash on top of the cover: the white text stays readable whatever
     colour the artwork is, and the card keeps its glass look. */
  .sd-card::after {
    content: "";
    position: absolute;
    inset: 0;
    background: linear-gradient(
      100deg,
      rgba(8, 8, 10, 0.84),
      rgba(8, 8, 10, 0.62) 58%,
      rgba(8, 8, 10, 0.46)
    );
    z-index: 0;
    pointer-events: none;
  }

  .sd-art {
    position: relative;
    z-index: 1;
    flex: 0 0 52px;
    width: 52px;
    height: 52px;
    border-radius: 7px;
    overflow: hidden;
    background: linear-gradient(135deg, rgba(255, 255, 255, 0.16), rgba(255, 255, 255, 0.05));
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.45);
  }
  .sd-art img {
    display: block;
    width: 100%;
    height: 100%;
    object-fit: cover;
  }
  .sd-note {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 22px;
    line-height: 1;
    color: rgba(255, 255, 255, 0.7);
  }

  .sd-text {
    position: relative;
    z-index: 1;
    flex: 1 1 auto;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 1px;
  }
  .sd-title,
  .sd-artist,
  .sd-album {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .sd-title {
    font-size: 14.5px;
    line-height: 18px;
    font-weight: 700;
    letter-spacing: 0.1px;
  }
  .sd-artist {
    font-size: 11.5px;
    line-height: 14px;
    font-weight: 500;
    color: rgba(255, 255, 255, 0.8);
  }
  .sd-album {
    font-size: 10.5px;
    line-height: 13px;
    color: rgba(255, 255, 255, 0.6);
  }

  @keyframes sd-in {
    from { opacity: 0; transform: translateY(9px) scale(0.985); }
    to   { opacity: 1; transform: none; }
  }
  @keyframes sd-out {
    from { opacity: 1; }
    to   { opacity: 0; transform: translateY(5px) scale(0.99); }
  }

  @media (prefers-reduced-motion: reduce) {
    .sd-toast {
      animation: none !important;
    }
  }
`;

const NowPlayingToast: FC<{
  track: NowPlayingTrack;
  onDismiss?: () => void;
}> = ({ track, onDismiss }) => {
  // The store is authoritative: when the track changes this same card
  // re-renders with the new text and cover, without being unmounted.
  const live = useSyncExternalStore(subscribeLive, getLiveState, getLiveState);
  const shown = live.track ?? track;

  // Steam's own dismiss (closes the popup). Kept in a ref: the hold timer must
  // call the latest one without re-arming on every render.
  const dismissRef = useRef(onDismiss);
  dismissRef.current = onDismiss;

  // Remember which card is on screen so a track change can update it in
  // place instead of pushing a second toast.
  useEffect(() => {
    if (!onDismiss) return;
    dismissVisible = onDismiss;
    return () => {
      if (dismissVisible === onDismiss) dismissVisible = null;
    };
  }, [onDismiss]);

  // Hold timer: every new track restarts it, so the card stays up as long as
  // prev/next keep coming. Only TOAST_MS after the last change does it fade,
  // then close for real.
  useEffect(() => {
    let exit: ReturnType<typeof setTimeout> | undefined;
    const hold = setTimeout(() => {
      setLiveLeaving(true);
      exit = setTimeout(() => {
        closing = true;
        try {
          dismissRef.current?.();
        } catch {
          /* already gone */
        }
      }, EXIT_MS);
    }, TOAST_MS - EXIT_MS);
    return () => {
      clearTimeout(hold);
      if (exit !== undefined) clearTimeout(exit);
      closing = false;
    };
  }, [live.activity]);

  return (
    <div className={live.leaving ? "sd-toast sd-leaving" : "sd-toast"}>
      <style>{CSS}</style>
      <div
        className="sd-card"
        style={
          shown.artUrl
            ? ({
                "--sd-cover": `url("${shown.artUrl}")`,
              } as CSSProperties)
            : undefined
        }
      >
        <div className="sd-art">
          {shown.artUrl ? (
            <img src={shown.artUrl} alt="" draggable={false} />
          ) : (
            <span className="sd-note">&#9834;</span>
          )}
        </div>
        <div className="sd-text">
          <div className="sd-title">{shown.title}</div>
          <div className="sd-artist">{shown.artist}</div>
          {shown.album ? <div className="sd-album">{shown.album}</div> : null}
        </div>
      </div>
    </div>
  );
};

/** Pushes a now-playing popup through Decky's toast host. */
export function showNowPlayingToast(track: NowPlayingTrack): void {
  // The mounted card subscribes to this store: it re-renders in place with
  // the new text and cover, and its hold timer restarts. No close, no
  // re-open, no fade.
  setLiveTrack(track);

  // A card is on screen: it already shows the new track. Never close it here.
  if (dismissVisible && !closing) {
    if (lastData) {
      lastData.title = track.title;
      lastData.body = [track.artist, track.album].filter(Boolean).join(" — ");
    }
    return;
  }

  const data: NowPlayingToastData = {
    title: track.title,
    body: [track.artist, track.album].filter(Boolean).join(" — "),
    // The component owns the exit. A long Steam duration keeps the popup
    // alive during a prev/next burst; Steam must not remove it on its own.
    duration: HOLD_MS,
    // Silent: the music already tells the story. `sound: 0` is the part Steam
    // actually honours; `playSound` alone still rang the default toast sound.
    sound: 0,
    playSound: false,
    showNewIndicator: false,
    // Clears the tray copy on its own (this only removes the QAM row).
    expiration: TRAY_MS,
    spotideckNowPlaying: track,
  };
  const g = globalThis as ToastHost;
  // A previous popup can still be waiting in Steam's queue: a fast burst, or
  // Steam not focused. Retarget that one instead of stacking stale popups
  // that Steam would show one after the other.
  const queued = g.NotificationStore?.m_rgNotificationToasts?.find(
    (n) => n?.data?.spotideckNowPlaying
  );
  try {
    if (queued?.data) {
      queued.data.title = data.title;
      queued.data.body = data.body;
      queued.data.spotideckNowPlaying = track;
      lastData = queued.data;
    } else {
      // One tray row at most: a new track replaces the previous notification
      // instead of stacking one entry per skip.
      try {
        lastToast?.dismiss();
      } catch {
        /* already expired */
      }
      lastToast = toaster.toast(data);
      lastData = data;
    }
  } catch (e) {
    console.warn("[SpotiDeck] now-playing toast failed", e);
  }
}

/**
 * Updates the current toast (visible or queued) with richer metadata, e.g.
 * when the full artist list arrives a moment after the first MPRIS event.
 * Never opens a new toast on its own.
 */
export function refreshNowPlayingToast(track: NowPlayingTrack): void {
  // A toast still waiting out the debounce must carry the new text too.
  if (pendingTrack && pendingTrack.trackId === track.trackId) {
    pendingTrack = track;
  }
  setLiveTrack(track);
  const body = [track.artist, track.album].filter(Boolean).join(" — ");
  if (dismissVisible && !closing) {
    if (lastData) {
      lastData.title = track.title;
      lastData.body = body;
    }
    return;
  }
  const g = globalThis as ToastHost;
  const queued = g.NotificationStore?.m_rgNotificationToasts?.find(
    (n) => n?.data?.spotideckNowPlaying
  );
  if (queued?.data) {
    queued.data.title = track.title;
    queued.data.body = body;
    queued.data.spotideckNowPlaying = track;
    lastData = queued.data;
  }
}

/**
 * Coalesces rapid prev/next into one popup for the final track. A normal skip
 * only waits SETTLE_MS (barely perceptible); a new track after that updates
 * the visible card in place.
 */
export function queueNowPlayingToast(track: NowPlayingTrack): void {
  pendingTrack = track;
  // Keep the visible card alive on every skip, even while the debounce below
  // is still holding the content update back.
  touchLive();
  if (pendingTimer !== undefined) clearTimeout(pendingTimer);
  pendingTimer = setTimeout(() => {
    pendingTimer = undefined;
    const next = pendingTrack;
    pendingTrack = null;
    if (next) showNowPlayingToast(next);
  }, SETTLE_MS);
}

function resetToastQueue(): void {
  if (pendingTimer !== undefined) {
    clearTimeout(pendingTimer);
    pendingTimer = undefined;
  }
  pendingTrack = null;
  // Close the popup for real: its pushed duration is long, so leaving it
  // behind would keep a stale card on screen after the plugin unloads.
  const dismiss = dismissVisible;
  dismissVisible = null;
  closing = true;
  try {
    dismiss?.();
  } catch {
    /* already gone */
  }
  try {
    lastToast?.dismiss();
  } catch {
    /* already expired */
  }
  lastToast = null;
  lastData = null;
  liveState = { track: null, leaving: false, activity: 0 };
  closing = false;
}

/**
 * Renders SpotiDeck's own now-playing popup instead of Decky's stock toast,
 * and fires it whenever the playing track changes. Other plugins' toasts are
 * handed back untouched. Returns the uninstaller.
 */
export function installNowPlayingToast(): () => void {
  const g = globalThis as ToastHost;
  // A plugin reload can evaluate this module again: drop the previous
  // listener, patch and sound hook first so a track never pops two toasts.
  g.__spotideckToastCleanup?.();
  g.__spotideckSoundCleanup?.();

  let done = false;
  const cleanup = () => {
    if (done) return;
    done = true;
    removeEventListener("spotify_update", listener);
    patch?.unpatch();
    clearPendingArtist();
    resetToastQueue();
    g.__spotideckSoundCleanup?.();
    if (g.__spotideckToastCleanup === cleanup) {
      delete g.__spotideckToastCleanup;
    }
  };

  // Steam ignores `playSound: false` for Decky toasts: the sound comes from
  // the notification type, played by NotificationStore.PlayNotificationSound.
  // Silence our own toasts only; every other notification keeps its sound.
  const ns = g.NotificationStore;
  if (ns && typeof ns.PlayNotificationSound === "function") {
    const original = ns.PlayNotificationSound;
    const patched = (notification: unknown) => {
      const data = (
        notification as { data?: { spotideckNowPlaying?: unknown } } | undefined
      )?.data;
      if (data?.spotideckNowPlaying) return;
      original.call(ns, notification);
    };
    const cleanupSound = () => {
      if (ns.PlayNotificationSound === patched) {
        ns.PlayNotificationSound = original;
      }
      if (g.__spotideckSoundCleanup === cleanupSound) {
        delete g.__spotideckSoundCleanup;
      }
    };
    ns.PlayNotificationSound = patched;
    g.__spotideckSoundCleanup = cleanupSound;
  }

  const host = g.__TOASTER_INSTANCE?.toastPatch?.object;
  const patch =
    host && typeof host.component === "function"
      ? replacePatch(host, "component", (args: unknown[]) => {
          const props = args[0] as ToastRenderProps | undefined;
          const track =
            props?.group?.notifications?.[0]?.data?.spotideckNowPlaying;
          // The Quick Access tray keeps Decky's compact row.
          if (!track || props?.location === 3) return callOriginal;
          return createElement(
            ErrorBoundary,
            null,
            // The key only changes when a *new* toast replaces an old one, so
            // the entrance/exit animation restarts there. A track change on
            // the visible card keeps the key and updates its content in place.
            createElement(NowPlayingToast, {
              key: track.trackId,
              track,
              onDismiss: props?.onDismiss,
            })
          );
        })
      : null;
  if (!patch) {
    console.warn(
      "[SpotiDeck] toast renderer unavailable; now-playing toast disabled"
    );
  }

  // The backend polls even with the QAM closed, so track changes are caught
  // here rather than inside the panel.
  let lastTrackId = "";
  let lastArtistLine = "";
  let primed = false;
  // Held track while waiting for Spicetify's complete artist list.
  let pendingArtistTrack: NowPlayingTrack | null = null;
  let pendingArtistTimer: ReturnType<typeof setTimeout> | undefined;
  const clearPendingArtist = () => {
    if (pendingArtistTimer !== undefined) {
      clearTimeout(pendingArtistTimer);
      pendingArtistTimer = undefined;
    }
    pendingArtistTrack = null;
  };
  const showPendingArtist = () => {
    if (pendingArtistTimer !== undefined) {
      clearTimeout(pendingArtistTimer);
      pendingArtistTimer = undefined;
    }
    const track = pendingArtistTrack;
    pendingArtistTrack = null;
    if (track) queueNowPlayingToast(track);
  };
  const onUpdate = (status: SpotifyStatus) => {
    if (!status.connected || !status.trackId) return;
    const artistLine = artistsLabel(status.artists, status.artist);
    if (!primed) {
      primed = true;
      lastTrackId = status.trackId;
      lastArtistLine = artistLine;
      // Warm the covers of what comes next: the first skip is then instant.
      prefetchUpcoming();
      return;
    }
    if (status.trackId !== lastTrackId) {
      lastTrackId = status.trackId;
      lastArtistLine = artistLine;
      clearPendingArtist();
      prefetchUpcoming();
      if (!status.playing || !status.title) return;
      const track: NowPlayingTrack = {
        trackId: status.trackId,
        title: status.title,
        artist: artistLine,
        album: status.album,
        artUrl: status.artUrl,
      };
      if (status.artists.length) {
        queueNowPlayingToast(track);
      } else {
        // MPRIS only has the main artist: give the backend a beat to deliver
        // the full list, then show anyway so the toast never goes missing.
        pendingArtistTrack = track;
        pendingArtistTimer = setTimeout(() => {
          pendingArtistTimer = undefined;
          showPendingArtist();
        }, ARTIST_WAIT_MS);
      }
      return;
    }
    // Same track: the complete list landed while the toast was held.
    if (pendingArtistTrack && status.artists.length) {
      lastArtistLine = artistLine;
      pendingArtistTrack = { ...pendingArtistTrack, artist: artistLine };
      showPendingArtist();
      return;
    }
    // The toast was already shown with the fallback (context failed or was
    // slow): update it in place when the full list finally arrives.
    if (status.artists.length && artistLine !== lastArtistLine) {
      lastArtistLine = artistLine;
      refreshNowPlayingToast({
        trackId: status.trackId,
        title: status.title,
        artist: artistLine,
        album: status.album,
        artUrl: status.artUrl,
      });
    }
  };
  const listener = addEventListener<[SpotifyStatus]>(
    "spotify_update",
    onUpdate
  );

  g.__spotideckToastCleanup = cleanup;
  return cleanup;
}
