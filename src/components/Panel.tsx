import { FC } from "react";
import { DialogButton, SliderField, SteamSpinner } from "@decky/ui";
import { useSpotify } from "../hooks/useSpotify";
import { AlbumArt } from "./AlbumArt";
import { TrackInfo } from "./TrackInfo";
import { Progress } from "./Progress";
import { Controls } from "./Controls";
import { Browse } from "./Browse";
import {
  panel,
  playerCoverWrap,
  centeredNotice,
  COLORS,
} from "../styles";

export const Panel: FC = () => {
  const { status, position, controls, backendDown, stalled, restart } =
    useSpotify();

  if (!status.connected) {
    return (
      <div style={panel}>
        <div style={centeredNotice}>
          {backendDown ? (
            <>
              <div style={{ fontSize: "13px" }}>
                SpotiDeck backend not responding
              </div>
              <div style={{ fontSize: "11px", color: COLORS.textMuted }}>
                Check the Decky logs (plugin_loader), then retry.
              </div>
              <DialogButton
                style={{ marginTop: "8px" }}
                onClick={() => restart()}
              >
                Retry
              </DialogButton>
            </>
          ) : stalled ? (
            <>
              <div style={{ fontSize: "13px" }}>Spotify did not start</div>
              <div style={{ fontSize: "11px", color: COLORS.textMuted }}>
                Check that the Spotify Flatpak is installed, then retry.
              </div>
              <DialogButton
                style={{ marginTop: "8px" }}
                onClick={() => restart()}
              >
                Restart Spotify
              </DialogButton>
            </>
          ) : (
            <>
              <SteamSpinner />
              <div style={{ fontSize: "13px" }}>
                {status.connecting
                  ? "Starting Spotify…"
                  : "Connecting to Spotify…"}
              </div>
              <div style={{ fontSize: "11px", color: COLORS.textMuted }}>
                Spotify starts automatically in the background
              </div>
            </>
          )}
        </div>
      </div>
    );
  }

  // Mobile-like player: large centred cover, title/artist/album, seek bar with
  // its times, then shuffle / previous / play-pause / next / like.
  return (
    <div style={panel}>
      <div style={playerCoverWrap}>
        <AlbumArt artUrl={status.artUrl} title={status.title} />
      </div>

      <TrackInfo
        title={status.title}
        artist={status.artist}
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
        liked={status.liked}
        canLike={status.canLike}
        disabled={!status.canControl}
        onToggle={controls.toggle}
        onNext={controls.next}
        onPrevious={controls.previous}
        onToggleShuffle={controls.toggleShuffle}
        onToggleLike={controls.toggleLike}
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
        label="Volume"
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
