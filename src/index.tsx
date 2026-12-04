import { definePlugin } from "@decky/api";
import { staticClasses } from "@decky/ui";
import { FaSpotify } from "react-icons/fa";
import { Panel } from "./components/Panel";
import { installNowPlayingToast } from "./nowPlayingToast";
import { resetPlaylistPicker } from "./components/PlaylistPicker";
import { refreshLocale } from "./i18n";
import { COLORS } from "./styles";

const TitleView = () => (
  <div
    className={staticClasses.Title}
    style={{ display: "flex", alignItems: "center", gap: "8px" }}
  >
    <FaSpotify style={{ color: COLORS.icon }} />
    <span>SpotiDeck</span>
  </div>
);

export default definePlugin(() => {
  // Follow the Spotify Flatpak's language (English fallback).
  refreshLocale();
  const uninstallToast = installNowPlayingToast();

  return {
    name: "SpotiDeck",
    titleView: <TitleView />,
    content: <Panel />,
    icon: <FaSpotify style={{ color: COLORS.icon }} />,
    onDismount() {
      // Deliberately does NOT stop Spotify: closing the QAM/plugin keeps music playing.
      uninstallToast();
      resetPlaylistPicker();
    },
  };
});
