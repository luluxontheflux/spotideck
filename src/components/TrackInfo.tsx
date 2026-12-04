import { FC } from "react";
import { Marquee } from "@decky/ui";
import { t, useLang } from "../i18n";
import {
  infoColumnCentered,
  titleStyleBig,
  artistStyleBig,
  albumStyleBig,
} from "../styles";

interface Props {
  title: string;
  artist: string;
  album: string;
  playing: boolean;
}

/** Big centred player header: title, artist, then the album it comes from. */
export const TrackInfo: FC<Props> = ({ title, artist, album, playing }) => {
  useLang();
  return (
    <div style={infoColumnCentered}>
      <Marquee
        play={playing}
        center
        fadeLength={18}
        delay={1.2}
        speed={36}
        style={titleStyleBig}
      >
        {title || t("nothingPlaying")}
      </Marquee>
      <div style={artistStyleBig} title={artist}>
        {artist || "—"}
      </div>
      {album ? (
        <div style={albumStyleBig} title={album}>
          {album}
        </div>
      ) : null}
    </div>
  );
};
