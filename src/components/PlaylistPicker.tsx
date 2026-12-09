import { FC, useState, useSyncExternalStore } from "react";
import { DialogButton, Focusable } from "@decky/ui";
import { FaCheck, FaMusic, FaPlus } from "react-icons/fa";
import * as api from "../api";
import { PlaylistEntry } from "../api";
import { t, useLang } from "../i18n";
import { openTextPrompt } from "./TextPrompt";
import {
  browseEmpty,
  browseRowSub,
  browseRowText,
  browseRowTitle,
  browseSectionTitle,
  pickerCover,
  pickerCoverOutline,
  pickerError,
  pickerFooter,
  pickerFooterButton,
  pickerFooterPrimary,
  pickerHeader,
  pickerNotice,
  pickerRow,
  pickerRowLabel,
  pickerToggle,
} from "../styles";

// ---------------------------------------------------------------------------
// "Add to playlist" screen.
//
// It replaces the whole QAM panel while open. The state lives outside React
// because Steam unmounts the QAM when its keyboard modal opens: a create/add
// started from the prompt must still land in the list when the panel remounts.
// ---------------------------------------------------------------------------

export interface PickerTrack {
  id: string;
  /** Album context: add/remove every one of its tracks at once. */
  ids?: string[];
  title: string;
  artist: string;
  album: string;
  artUrl: string;
}

/** Comma-separated ids, the form the backend understands for multi-track. */
function pickerIds(track: PickerTrack): string {
  return (track.ids && track.ids.length ? track.ids : [track.id]).join(",");
}

type PickerState = {
  open: boolean;
  track: PickerTrack | null;
  playlists: PlaylistEntry[] | null;
  loading: boolean;
  error: string;
  notice: string;
  creating: boolean;
  busy: Record<string, "add" | "remove">;
};

let pickerState: PickerState = {
  open: false,
  track: null,
  playlists: null,
  loading: false,
  error: "",
  notice: "",
  creating: false,
  busy: {},
};

const pickerSubs = new Set<() => void>();
let pickerLoadSeq = 0;

function pickerEmit(): void {
  pickerSubs.forEach((cb) => cb());
}

function pickerSet(
  patch: Partial<PickerState> | ((s: PickerState) => Partial<PickerState>)
): void {
  const next = typeof patch === "function" ? patch(pickerState) : patch;
  pickerState = { ...pickerState, ...next };
  pickerEmit();
}

function pickerSubscribe(cb: () => void): () => void {
  pickerSubs.add(cb);
  return () => {
    pickerSubs.delete(cb);
  };
}

function pickerSnapshot(): PickerState {
  return pickerState;
}

function errorText(code: string | undefined): string {
  if (!code) {
    return "";
  }
  if (code === "cdp" || code === "no-spicetify") {
    return t("spotifyNotResponding");
  }
  if (code === "bad-track") {
    return t("badTrack");
  }
  if (code === "bad-id") {
    return t("badPlaylist");
  }
  if (code === "rootlist") {
    return t("loadPlaylistsFailed");
  }
  if (code === "bad-name") {
    return t("badName");
  }
  if (code === "create-failed") {
    return t("createFailed");
  }
  return code;
}

function loadPlaylists(track: PickerTrack): void {
  const seq = ++pickerLoadSeq;
  pickerSet({
    loading: true,
    error: "",
    notice: "",
    playlists: null,
    busy: {},
  });
  api
    .playlistPicker(pickerIds(track))
    .then((res) => {
      if (seq !== pickerLoadSeq) {
        return;
      }
      if (res && !res.error) {
        pickerSet({
          loading: false,
          playlists: res.playlists || [],
          error: "",
        });
      } else {
        pickerSet({
          loading: false,
          playlists: [],
          error: errorText(res?.error) || t("loadPlaylistsFailed"),
        });
      }
    })
    .catch(() => {
      if (seq !== pickerLoadSeq) {
        return;
      }
      pickerSet({
        loading: false,
        playlists: [],
        error: t("cannotReachSpotify"),
      });
    });
}

export function openPlaylistPicker(track: PickerTrack): void {
  pickerLoadSeq++;
  pickerState = {
    ...pickerState,
    open: true,
    track,
    playlists: null,
    loading: true,
    error: "",
    notice: "",
    creating: false,
    busy: {},
  };
  pickerEmit();
  loadPlaylists(track);
}

export function closePlaylistPicker(): void {
  pickerLoadSeq++;
  pickerState = {
    ...pickerState,
    open: false,
    track: null,
    playlists: null,
    loading: false,
    error: "",
    notice: "",
    creating: false,
    busy: {},
  };
  pickerEmit();
}

export function resetPlaylistPicker(): void {
  closePlaylistPicker();
}

export function usePlaylistPicker(): PickerState {
  return useSyncExternalStore(pickerSubscribe, pickerSnapshot);
}

function changeMembership(entry: PlaylistEntry, add: boolean): void {
  const track = pickerState.track;
  if (
    !track ||
    entry.canAdd === false ||
    pickerState.busy[entry.uri] ||
    (add && entry.contains !== false) ||
    (!add && entry.contains !== true)
  ) {
    return;
  }

  // Optimistic: the checkbox flips immediately. If Spotify refuses, the row
  // goes back to its previous state and the error is shown below the list.
  pickerSet((s) => ({
    busy: { ...s.busy, [entry.uri]: add ? "add" : "remove" },
    error: "",
    notice: "",
    playlists:
      s.playlists?.map((p) =>
        p.uri === entry.uri ? { ...p, contains: add } : p
      ) || null,
  }));

  const request = add
    ? api.playlistAdd(pickerIds(track), entry.uri)
    : api.playlistRemove(pickerIds(track), entry.uri);

  request
    .then((res) => {
      if (!pickerState.open || pickerState.track?.id !== track.id) {
        return;
      }
      const ok = !!res?.ok;
      pickerSet((s) => {
        const busy = { ...s.busy };
        delete busy[entry.uri];
        return {
          busy,
          notice: ok
            ? add
              ? t("addedTo", { name: entry.name })
              : t("removedFrom", { name: entry.name })
            : "",
          error: ok
            ? ""
            : errorText(res?.error) ||
              (add ? t("addFailed") : t("removeFailed")),
          playlists:
            s.playlists?.map((p) =>
              p.uri === entry.uri ? { ...p, contains: ok ? add : !add } : p
            ) || null,
        };
      });
    })
    .catch(() => {
      if (!pickerState.open || pickerState.track?.id !== track.id) {
        return;
      }
      pickerSet((s) => {
        const busy = { ...s.busy };
        delete busy[entry.uri];
        return {
          busy,
          notice: "",
          error: t("cannotReachSpotify"),
          playlists:
            s.playlists?.map((p) =>
              p.uri === entry.uri ? { ...p, contains: !add } : p
            ) || null,
        };
      });
    });
}

function createPlaylist(name: string): void {
  const track = pickerState.track;
  if (!track || pickerState.creating) {
    return;
  }
  pickerSet({ creating: true, error: "", notice: t("creating") });
  api
    .playlistCreate(name, pickerIds(track))
    .then((res) => {
      if (!pickerState.open || pickerState.track?.id !== track.id) {
        return;
      }
      if (!res || res.error || !res.playlist) {
        pickerSet({
          creating: false,
          notice: "",
          error: errorText(res?.error) || t("createFailed"),
        });
        return;
      }
      const created = res.playlist;
      const added = res.added === true;
      // Leave the cover empty when Spotify has not built the mosaic yet: the
      // Cover component shows the dashed note slot until the next load.
      pickerSet((s) => {
        const playlists = (s.playlists || []).filter(
          (p) => p.uri !== created.uri
        );
        return {
          creating: false,
          playlists: [created, ...playlists],
          notice: added
            ? t("playlistCreatedAdded", { name: created.name })
            : res.addError
            ? t("playlistCreatedAddFailed", { name: created.name })
            : t("playlistCreated", { name: created.name }),
          error: res.addError ? t("addFailed") : "",
        };
      });
    })
    .catch(() => {
      if (!pickerState.open || pickerState.track?.id !== track.id) {
        return;
      }
      pickerSet({
        creating: false,
        notice: "",
        error: t("cannotReachSpotify"),
      });
    });
}

const Cover: FC<{ src: string }> = ({ src }) => {
  // Spotify gives new/empty playlists no mosaic at all. Show the same dashed
  // slot as "New playlist" with a note inside instead of an empty dark box.
  const [failedSrc, setFailedSrc] = useState<string | null>(null);
  if (!src || failedSrc === src) {
    return (
      <div style={pickerCoverOutline}>
        <FaMusic size={16} />
      </div>
    );
  }
  return (
    <img
      key={src}
      src={src}
      alt=""
      style={pickerCover}
      onError={() => setFailedSrc(src)}
    />
  );
};

export const PlaylistPicker: FC = () => {
  const s = useSyncExternalStore(pickerSubscribe, pickerSnapshot);
  useLang();
  const track = s.track;

  if (!track) {
    return null;
  }

  const openCreate = () => {
    if (s.creating) {
      return;
    }
    openTextPrompt({
      title: t("createTitle"),
      placeholder: t("createPlaceholder"),
      submitLabel: t("createSubmit"),
      onSubmit: createPlaylist,
    });
  };

  const count = s.playlists?.length || 0;

  return (
    <div>
      {/* Same pure-white focus as the browse rows. */}
      <style>{`
        .spotideck-row.gpfocus,
        .spotideck-row.gpfocuswithin,
        .spotideck-pick-row.gpfocus,
        .spotideck-pick-row.gpfocuswithin {
          background: #ffffff !important;
          color: #000000 !important;
        }
      `}</style>

      <div style={pickerHeader}>
        <Cover src={track.artUrl} />
        <div style={browseRowText}>
          <div style={browseRowTitle}>
            {track.title || t("unknownTrack")}
          </div>
          <div style={browseRowSub}>{track.artist}</div>
        </div>
      </div>

      <div style={browseSectionTitle}>
        {t("playlists")}
        {count ? ` · ${count}` : ""}
      </div>

      {/* Same row shape as a playlist: cover slot on the left, title and
          subtitle on the right. It stays the first entry of the list. */}
      <DialogButton
        className="spotideck-pick-row"
        style={pickerRow}
        disabled={s.creating}
        onClick={openCreate}
      >
        <div style={pickerRowLabel}>
          <div style={pickerCoverOutline}>
            <FaPlus size={16} />
          </div>
          <div style={browseRowText}>
            <div style={browseRowTitle}>
              {s.creating ? t("creating") : t("newPlaylist")}
            </div>
            <div style={browseRowSub}>{t("createAndAdd")}</div>
          </div>
        </div>
      </DialogButton>

      {s.loading ? (
        <div style={browseEmpty}>{t("loading")}</div>
      ) : s.playlists && s.playlists.length > 0 ? (
        s.playlists.map((p) => {
          const busy = s.busy[p.uri];
          const known = p.contains === true || p.contains === false;
          const canAdd = p.canAdd !== false;
          const sub = !known
            ? t("checking")
            : !canAdd
            ? t("readOnly")
            : busy === "remove"
            ? t("removing")
            : busy === "add"
            ? t("adding")
            : p.contains === true
            ? t("alreadyIn")
            : t("addToThis");
          return (
            <DialogButton
              key={p.uri}
              className="spotideck-pick-row"
              style={pickerRow}
              disabled={!known || !canAdd || !!busy}
              onClick={() => changeMembership(p, p.contains !== true)}
            >
              <div style={pickerRowLabel}>
                <Cover src={p.img} />
                <div style={browseRowText}>
                  <div style={browseRowTitle}>{p.name}</div>
                  <div style={browseRowSub}>{sub}</div>
                </div>
                <div
                  style={{
                    ...pickerToggle,
                    opacity: !known || !canAdd ? 0.35 : 1,
                  }}
                >
                  {p.contains === true ? <FaCheck size={12} /> : null}
                </div>
              </div>
            </DialogButton>
          );
        })
      ) : !s.error ? (
        <div style={browseEmpty}>{t("noPlaylists")}</div>
      ) : null}

      {s.notice ? <div style={pickerNotice}>{s.notice}</div> : null}
      {s.error ? <div style={pickerError}>{s.error}</div> : null}

      <Focusable flow-children="horizontal" style={pickerFooter}>
        <DialogButton
          style={pickerFooterButton}
          onClick={closePlaylistPicker}
        >
          {t("back")}
        </DialogButton>
        <DialogButton
          style={pickerFooterPrimary}
          onClick={closePlaylistPicker}
        >
          {t("done")}
        </DialogButton>
      </Focusable>
    </div>
  );
};
