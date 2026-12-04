import { FC, useEffect, useState } from "react";
import { DialogButton, SliderField, SteamSpinner } from "@decky/ui";
import { refreshLocale, t, useLang } from "../i18n";
import { useSpotify } from "../hooks/useSpotify";
import { AlbumArt } from "./AlbumArt";
import { TrackInfo } from "./TrackInfo";
import { Progress } from "./Progress";
import { Controls } from "./Controls";
import { TrackLinks } from "./TrackLinks";
import { UpdateBanner } from "./UpdateBanner";
import { Browse, resetBrowseView } from "./Browse";
import {
  PlaylistPicker,
  openPlaylistPicker,
  resetPlaylistPicker,
  usePlaylistPicker,
} from "./PlaylistPicker";
import { consumeReset, noteUnmounted } from "../qam";
import { artistsLabel } from "../format";
import {
  panel,
  playerCoverWrap,
  centeredNotice,
  COLORS,
} from "../styles";

export const Panel: FC = () => {
  // First hook on purpose: reset the navigation before any store subscriber
  // (the picker, Browse) mounts, so the panel opens on its first page without
  // a visible flash of the previous screen.
  useState(() => {
    if (consumeReset()) {
      resetBrowseView();
      resetPlaylistPicker();
    }
    return true;
  });

  // Steam unmounts this panel when the QAM closes, when another plugin tab is
  // picked or when Back returns to the Decky list: remember it so the next
  // mount starts fresh. A keyboard prompt is excluded (see qam.ts).
  useEffect(() => () => noteUnmounted(), []);

  const { status, position, controls, backendDown, stalled, restart, refresh } =
    useSpotify();
  const picker = usePlaylistPicker();
  useLang();

  // The plugin can load before Spicetify has injected Locale; retry when the
  // panel mounts. Once resolved, this is a no-op.
  useEffect(() => {
    refreshLocale();
  }, []);

  if (!status.connected) {
    return (
      <div style={panel}>
        <div style={centeredNotice}>
          {backendDown ? (
            <>
              <div style={{ fontSize: "13px" }}>
                {t("backendDownTitle")}
              </div>
              <div style={{ fontSize: "11px", color: COLORS.textMuted }}>
                {t("backendDownBody")}
              </div>
              <DialogButton
                style={{ marginTop: "8px" }}
                onClick={() => refresh()}
              >
                {t("retry")}
              </DialogButton>
            </>
          ) : stalled ? (
            <>
              <div style={{ fontSize: "13px" }}>{t("spotifyNotStarted")}</div>
              <div style={{ fontSize: "11px", color: COLORS.textMuted }}>
                {t("spotifyNotStartedBody")}
              </div>
              <DialogButton
                style={{ marginTop: "8px" }}
                onClick={() => restart()}
              >
                {t("restartSpotify")}
              </DialogButton>
            </>
          ) : (
            <>
              <SteamSpinner />
              <div style={{ fontSize: "13px" }}>
                {status.connecting
                  ? t("startingSpotify")
                  : t("connectingSpotify")}
              </div>
              <div style={{ fontSize: "11px", color: COLORS.textMuted }}>
                {t("startsAutomatically")}
              </div>
            </>
          )}
        </div>
      </div>
    );
  }

  // The picker takes over the whole panel; the player and browsing stay
  // mounted only when it is closed.
  if (picker.open) {
    return (
      <div style={panel}>
        <PlaylistPicker />
      </div>
    );
  }

  // Mobile-like player: large centred cover, title/artist/album, seek bar with
  // its times, then shuffle / previous / play-pause / next / like / playlist.
  // The artist line lists every credited artist, not just the main one.
  const artistLine = artistsLabel(status.artists, status.artist);

  return (
    <div style={panel}>
      <UpdateBanner />
      <div style={playerCoverWrap}>
        <AlbumArt artUrl={status.artUrl} title={status.title} />
      </div>

      <TrackInfo
        title={status.title}
        artist={artistLine}
        album={status.album}
        playing={status.playing}
      />

      <Progress
        position={position}
        duration={status.duration}
        trackId={status.trackId}
        onSeek={controls.seek}
      />

      <Controls
        playing={status.playing}
        shuffle={status.shuffle}
        canShuffle={status.canShuffle}
        liked={status.liked}
        canLike={status.canLike}
        disabled={!status.canControl}
        onToggle={controls.toggle}
        onNext={controls.next}
        onPrevious={controls.previous}
        onToggleShuffle={controls.toggleShuffle}
        onToggleLike={controls.toggleLike}
        canOpenPlaylists={!!status.trackId}
        onOpenPlaylists={() =>
          openPlaylistPicker({
            id: status.trackId,
            title: status.title,
            artist: artistLine,
            album: status.album,
            artUrl: status.artUrl,
          })
        }
      />

      {/* Album / Artist pages for the current track. */}
      <TrackLinks
        albumUri={status.albumUri}
        artists={status.artists}
        artUrl={status.artUrl}
        artistImg={status.artistImg}
      />

      {/* Compact volume: no outer padding and a tighter label row. */}
      <style>{`
        .spotideck-volume {
          padding-top: 0 !important;
          padding-bottom: 0 !important;
        }
        .spotideck-volume > div > div:first-child {
          margin-bottom: 2px !important;
        }
      `}</style>
      <SliderField
        className="spotideck-volume"
        bottomSeparator="none"
        label={t("volume")}
        value={Math.round(status.volume * 100)}
        min={0}
        max={100}
        step={5}
        showValue
        valueSuffix="%"
        onChange={(v: number) => controls.setVolume(v / 100)}
      />

      <Browse />
    </div>
  );
};
