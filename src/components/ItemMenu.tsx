import { FC, Fragment } from "react";
import {
  Menu,
  MenuGroup,
  MenuItem,
  MenuSeparator,
  showContextMenu,
} from "@decky/ui";
import { toaster } from "@decky/api";
import * as api from "../api";
import { ContextMenuData, ContextMenuItem } from "../api";
import { t } from "../i18n";
import { markMenuActivity } from "../qam";
import { openPlaylistPicker, PickerTrack } from "./PlaylistPicker";

// Browse imports this module for the row/page menus, so navigation is pushed
// in from Browse at start-up instead of importing it back (no cycle).
type NavPage = { kind: "artist" | "album"; id: string };
let browseNavigator: ((page: NavPage) => void) | null = null;

export function setBrowseNavigator(fn: (page: NavPage) => void): void {
  browseNavigator = fn;
}

function goBrowse(page: NavPage): void {
  if (browseNavigator) {
    browseNavigator(page);
  }
}

// ---------------------------------------------------------------------------
// Native-looking right-click menu.
//
// Spotify's own menu cannot be hosted in the QAM, so the backend rebuilds the
// same entries from the platform APIs and the labels come from Spotify's
// translation table. This file only renders them with Steam's Menu/MenuItem
// (the same components as the multi-artist picker) and routes the actions.
// ---------------------------------------------------------------------------

export interface MenuInfo {
  kind: string;
  id: string;
  title: string;
  artist: string;
  album: string;
  artUrl: string;
  ids?: string[];
}

function uriId(uri: string): string {
  return (uri || "").split(":").pop() || "";
}

function toast(title: string, body: string): void {
  try {
    toaster.toast({ title, body });
  } catch {
    // A failed toast must never break the action itself.
  }
}

function failed(): void {
  toast("SpotiDeck", t("actionFailed"));
}

/** Element a menu should anchor to, captured before the async backend call. */
export function anchorOf(evt: {
  currentTarget?: EventTarget | null;
} | null): HTMLElement | undefined {
  const el = evt?.currentTarget;
  return el instanceof HTMLElement ? el : undefined;
}

function pickerTrack(data: ContextMenuData, info: MenuInfo): PickerTrack {
  const title = data.title || info.title;
  const artist =
    data.artistName || info.artist || (data.kind === "album" ? info.artist : "");
  return {
    id:
      data.trackIds && data.trackIds.length
        ? uriId(data.trackIds[0])
        : info.id || uriId(data.uri || ""),
    ids: data.trackIds && data.trackIds.length ? data.trackIds : undefined,
    title,
    artist,
    album: data.kind === "album" ? title : info.album,
    artUrl: info.artUrl,
  };
}

function openMore(
  uri: string,
  info: MenuInfo,
  context: string,
  anchor?: HTMLElement
): void {
  markMenuActivity();
  api
    .contextMenu(uri, context)
    .then((data) => {
      if (!data || data.error || !data.items || data.items.length === 0) {
        failed();
        return;
      }
      markMenuActivity();
      showContextMenu(
        <ItemMenu
          data={data}
          info={info}
          context={context}
          anchor={anchor}
        />,
        anchor
      );
    })
    .catch(() => failed());
}

/**
 * Open the Spotify context menu for `uri`. `info` carries what the browse row
 * already knows (cover, artist line) so "Add to playlist" can show the same
 * header as the transport picker.
 */
export function openItemMenu(
  uri: string,
  info: MenuInfo,
  context = "",
  anchor?: HTMLElement
): void {
  if (!uri || !uri.startsWith("spotify:")) {
    return;
  }
  openMore(uri, info, context, anchor);
}

/** Album / artist page "More…" button and its Y shortcut. */
export function openPageMenu(
  kind: string,
  id: string,
  title: string,
  sub: string,
  artUrl: string,
  anchor?: HTMLElement
): void {
  openItemMenu(
    `spotify:${kind}:${id}`,
    { kind, id, title, artist: sub, album: title, artUrl },
    "",
    anchor
  );
}

// --- Share ---------------------------------------------------------------- //

function sharePage(data: ContextMenuData, info: MenuInfo): string {
  if (data.shareUrl) {
    return data.shareUrl;
  }
  return `https://open.spotify.com/${data.kind || info.kind}/${
    info.id || uriId(data.uri || "")
  }`;
}

function openShare(
  data: ContextMenuData,
  info: MenuInfo,
  anchor?: HTMLElement
): void {
  const page = sharePage(data, info);
  const enc = encodeURIComponent(page);
  const social: Array<{ label: string; url: string }> = [
    { label: t("shareWhatsApp"), url: `https://wa.me/?text=${enc}` },
    {
      label: t("shareTwitter"),
      url: `https://twitter.com/intent/tweet?url=${enc}`,
    },
    {
      label: t("shareFacebook"),
      url: `https://www.facebook.com/sharer/sharer.php?u=${enc}`,
    },
    {
      label: t("shareTelegram"),
      url: `https://t.me/share/url?url=${enc}`,
    },
    {
      label: t("shareReddit"),
      url: `https://www.reddit.com/submit?url=${enc}`,
    },
    {
      label: t("shareGmail"),
      url: `https://mail.google.com/mail/?view=cm&fs=1&tf=1&body=${enc}`,
    },
  ];

  const copy = (action: string) => {
    api.contextMenuAction(action, data.uri || "").then((res) => {
      if (res && res.ok) {
        toast("SpotiDeck", t("copied"));
      } else {
        failed();
      }
    });
  };

  const open = (url: string) => {
    api.openUrl(url).catch(() => failed());
  };

  markMenuActivity();
  showContextMenu(
    <Menu label={t("share")} cancelText={t("back")} onCancel={markMenuActivity}>
      <MenuItem onClick={() => copy("copy-link")}>{t("copyLink")}</MenuItem>
      <MenuItem onClick={() => copy("copy-uri")}>{t("copyUri")}</MenuItem>
      <MenuItem onClick={() => copy("copy-embed")}>{t("embedCode")}</MenuItem>
      <MenuSeparator />
      {social.map((s) => (
        <MenuItem key={s.label} onClick={() => open(s.url)}>
          {s.label}
        </MenuItem>
      ))}
    </Menu>,
    anchor
  );
}

// --- Sleep timer ----------------------------------------------------------- //

function openSleep(anchor?: HTMLElement): void {
  const set = (choice: string | number) => {
    api
      .sleepTimer(choice)
      .then((res) => {
        if (res && !res.error) {
          toast(
            "SpotiDeck",
            choice === "off" ? t("sleepOffDone") : t("sleepSet")
          );
        } else {
          failed();
        }
      })
      .catch(() => failed());
  };
  const minutes = [5, 10, 15, 30, 45];
  markMenuActivity();
  showContextMenu(
    <Menu
      label={t("sleepTimer")}
      cancelText={t("back")}
      onCancel={markMenuActivity}
    >
      {minutes.map((n) => (
        <MenuItem key={n} onClick={() => set(n)}>
          {t("sleepMinutes", { n })}
        </MenuItem>
      ))}
      <MenuItem onClick={() => set(60)}>{t("sleepHour")}</MenuItem>
      <MenuItem onClick={() => set("track")}>{t("sleepEndTrack")}</MenuItem>
      <MenuSeparator />
      <MenuItem onClick={() => set("off")}>{t("sleepOff")}</MenuItem>
    </Menu>,
    anchor
  );
}

// --- Credits --------------------------------------------------------------- //

function openCredits(uri: string, title: string, anchor?: HTMLElement): void {
  api
    .contextMenuAction("credits", uri)
    .then((res) => {
      if (!res || res.error || !res.groups || res.groups.length === 0) {
        failed();
        return;
      }
      markMenuActivity();
      showContextMenu(
        <Menu
          label={`${title} — ${t("credits")}`}
          cancelText={t("back")}
          onCancel={markMenuActivity}
        >
          {res.groups.map((g) => (
            <MenuGroup key={g.name} label={g.name}>
              {g.entries.map((e, i) => (
                <MenuItem key={`${g.name}-${i}`} disabled>
                  {e.role ? `${e.name} — ${e.role}` : e.name}
                </MenuItem>
              ))}
            </MenuGroup>
          ))}
        </Menu>,
        anchor
      );
    })
    .catch(() => failed());
}

// --- Main menu ------------------------------------------------------------- //

const ItemMenu: FC<{
  data: ContextMenuData;
  info: MenuInfo;
  context: string;
  anchor?: HTMLElement;
}> = ({ data, info, context, anchor }) => {
  const uri = data.uri || "";

  const run = (item: ContextMenuItem) => {
    switch (item.id) {
      case "add-to-playlist":
        openPlaylistPicker(pickerTrack(data, info));
        return;
      case "share":
        openShare(data, info, anchor);
        return;
      case "sleep":
        openSleep(anchor);
        return;
      case "credits":
        openCredits(uri, data.title || info.title, anchor);
        return;
      case "artist": {
        const artistId = uriId(data.artistUri || "");
        if (artistId) {
          markMenuActivity();
          goBrowse({ kind: "artist", id: artistId });
        }
        return;
      }
      case "album": {
        const albumId = uriId(data.albumUri || "");
        if (albumId) {
          markMenuActivity();
          goBrowse({ kind: "album", id: albumId });
        }
        return;
      }
      case "radio":
        api
          .contextMenuAction("radio", uri, context)
          .then((res) => {
            if (res && res.ok && res.playlist) {
              void api.playUri(res.playlist);
              return;
            }
            failed();
          })
          .catch(() => failed());
        return;
      case "hide":
        api
          .contextMenuAction("hide", uri, context)
          .then((res) => {
            if (!res || !res.ok) {
              failed();
            }
          })
          .catch(() => failed());
        return;
      case "report":
        api
          .contextMenuAction("report", uri, context)
          .then((res) => {
            if (res && res.ok && res.url) {
              void api.openUrl(res.url);
              return;
            }
            failed();
          })
          .catch(() => failed());
        return;
      default:
        api
          .contextMenuAction(item.id, uri, context)
          .then((res) => {
            if (!res || !res.ok) {
              failed();
            }
          })
          .catch(() => failed());
    }
  };

  let previousGroup = "";
  return (
    <Menu
      label={data.title || t("menuMore")}
      cancelText={t("back")}
      onCancel={markMenuActivity}
    >
      {(data.items || []).map((item, i) => {
        const separator = previousGroup !== "" && previousGroup !== item.group;
        previousGroup = item.group || "";
        return (
          <Fragment key={`${item.id}-${i}`}>
            {separator ? <MenuSeparator /> : null}
            <MenuItem onClick={() => run(item)}>{item.label}</MenuItem>
          </Fragment>
        );
      })}
    </Menu>
  );
};
