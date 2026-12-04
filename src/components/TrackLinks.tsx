import { FC, ReactNode, useState } from "react";
import {
  DialogButton,
  Focusable,
  Menu,
  MenuItem,
  showContextMenu,
} from "@decky/ui";
import { FaCompactDisc, FaUser } from "react-icons/fa";
import { t, useLang } from "../i18n";
import { TrackArtist } from "../api";
import { openBrowsePage } from "./Browse";
import { markMenuActivity } from "../qam";
import {
  trackLinkRow,
  trackLinkButton,
  trackLinkArt,
  trackLinkIcon,
} from "../styles";

interface Props {
  albumUri: string;
  artists: TrackArtist[];
  artUrl: string;
  artistImg: string;
}

// Last id of a Spotify URI (`spotify:album:<id>` -> `<id>`).
function uriId(uri: string): string {
  return (uri || "").split(":").pop() || "";
}

// Mini cover / profile picture, with a generic icon when there is no image
// (or when Spotify's CDN URL fails to load).
const MiniArt: FC<{ src: string; fallback: ReactNode }> = ({
  src,
  fallback,
}) => {
  const [broken, setBroken] = useState(false);
  if (!src || broken) {
    return <span style={trackLinkIcon}>{fallback}</span>;
  }
  return (
    <img
      src={src}
      alt=""
      style={trackLinkArt}
      onError={() => setBroken(true)}
    />
  );
};

/**
 * "Album" / "Artist" shortcuts under the transport controls. Both are as thick
 * as the control buttons and share the QAM width equally. A track with several
 * artists opens Steam's native list menu so the user can pick the right page.
 */
export const TrackLinks: FC<Props> = ({
  albumUri,
  artists,
  artUrl,
  artistImg,
}) => {
  useLang();
  const albumId = uriId(albumUri);
  const list = artists.filter((a) => a.uri);

  const openArtist = (uri: string) => {
    const id = uriId(uri);
    if (id) {
      // Picking an artist from the native menu remounts the panel: mark the
      // menu as a transient overlay so the browse reset does not replace the
      // artist page with the first page on that remount.
      markMenuActivity();
      openBrowsePage({ kind: "artist", id });
    }
  };

  const onArtist = (e: MouseEvent) => {
    if (list.length > 1) {
      markMenuActivity();
      showContextMenu(
        <Menu
          label={t("pageArtist")}
          cancelText={t("back")}
          onCancel={() => markMenuActivity()}
        >
          {list.map((a) => (
            <MenuItem key={a.uri} onClick={() => openArtist(a.uri)}>
              {a.name}
            </MenuItem>
          ))}
        </Menu>,
        e.currentTarget || undefined
      );
    } else if (list[0]) {
      openArtist(list[0].uri);
    }
  };

  return (
    <Focusable flow-children="horizontal" style={trackLinkRow}>
      <DialogButton
        style={trackLinkButton}
        disabled={!albumId}
        onClick={() => {
          if (albumId) {
            openBrowsePage({ kind: "album", id: albumId });
          }
        }}
      >
        <MiniArt
          key={artUrl}
          src={artUrl}
          fallback={<FaCompactDisc size={13} />}
        />
        <span>{t("pageAlbum")}</span>
      </DialogButton>

      <DialogButton
        style={trackLinkButton}
        disabled={list.length === 0}
        onClick={onArtist}
      >
        <MiniArt
          key={artistImg}
          src={artistImg}
          fallback={<FaUser size={12} />}
        />
        <span>{t("pageArtist")}</span>
      </DialogButton>
    </Focusable>
  );
};
