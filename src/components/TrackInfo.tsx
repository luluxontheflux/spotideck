import { FC } from "react";
import { Marquee } from "@decky/ui";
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
        {title || "Nothing playing"}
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
