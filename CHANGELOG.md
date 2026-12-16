# Changelog

## 1.4.0 — 2026-12-16

### Added

- **Automatic updates**: a switch at the bottom of the Browse tabs (Recent,
  Search, Library) installs new GitHub releases as soon as the panel opens,
  without pressing Install. It is **on by default**; turning it off brings
  back the manual Install banner.
  - The choice is saved in Decky's plugin settings and survives restarts,
    plugin reloads and plugin updates.
  - A failed automatic install is not retried in a loop; the error banner is
    shown instead.

### Improved

- **Now-playing toast**: the album cover is used as a softly blurred
  background (with a light outline for contrast) instead of a flat grey card.
  Tracks without artwork keep the grey background.

## 1.3.0 — 2026-12-09

### Added

- **Native context menus**: press **X** on any track, album, artist or
  playlist row (or **More…** on the album and artist pages) to open a
  Steam-native menu with the same actions as Spotify's right-click menu:
  add to playlist, like/save, queue, hide/show in this album or playlist,
  exclude from the taste profile, sleep timer, radio, go to artist / album,
  credits, download, follow, don't-play-this-artist, report and share.
  - Labels follow Spotify's language (English or French) and toggle to the
    live state: like/unlike, save/remove, follow/unfollow, hide/show.
  - **Share** copies the link, the URI or the embed code, and opens
    WhatsApp, X, Facebook, Telegram, Reddit or Gmail with the track.
  - **Sleep timer**: 5, 10, 15, 30 or 45 minutes, 1 hour, end of track, or
    turn the running timer off.
  - **View credits** lists the artists, composition and production credits
    Spotify exposes for the track.
  - **Add to playlist** on an album adds every track of the album and skips
    the ones already in the playlist.
- **Audio balance**: a second slider under Volume mixes Spotify against the
  rest of the system (game, browser, system sounds), like a party chat mix.
  Centred both sides play at their normal level; moving right attenuates
  everything except Spotify, moving left attenuates Spotify. The two live
  percentages are shown next to the label, and the part of the track not yet
  reached (the Spotify side) is painted Spotify green. Only attenuation is
  used, so nothing can clip.
  - Voice chat (Discord/Vesktop/Steamcord) and notification/UI sounds are
    never touched.
  - The level is remembered across restarts and re-applied to new streams
    (a game launched after moving the slider is caught immediately).
  - Everything is restored when the slider returns to the centre or the plugin
    is unloaded.

### Notes

- Requires `pactl` (PipeWire/PulseAudio), already present on SteamOS. No extra
  permission is needed: the backend runs as the deck user.

## 1.2.0 — 2026-12-04

First public update since 1.0.43. This release turns the player into a full
Spotify browser and adds self-updates from GitHub.

### Added

- **GitHub updates**: SpotiDeck checks the latest release and shows an
  **Update vX available — Install** button above the cover. One click
  downloads the official ZIP, validates it, installs it in place and asks
  Decky to reload the plugin. Checks are cached for one hour and stay silent
  when offline.
- **Browse**: Recent, Search and Library tabs in the QAM, with album, artist
  and playlist pages, **Play all**, and album art.
- **Album / Artist shortcuts** for the current track, including a native
  Steam list menu when several artists are credited.
- **Playlist picker**: add or remove the current track from your playlists and
  create a new playlist without leaving the QAM.
- **Spotify language**: the interface follows the Spotify Flatpak language
  (English and French; other locales fall back to English).
- **Multi-artist display** in the player, the now-playing toast and every
  browse page.

### Improved

- **Instant context**: the next and previous tracks are prefetched and cached
  per track, so the toast and the Album/Artist buttons no longer wait for
  Spotify.
- **Shuffle**: the button reflects Spotify's real state and is disabled in
  radio/autoplay contexts where Spotify refuses to toggle it.
- **Like button**: no longer disappears or blinks during a seek, a volume
  change or a like.
- **Back navigation**: returning from an album/artist page goes back to the
  very top of the plugin, with the three tabs visible.
- **Layout**: more breathing room under Decky's sticky bar; album and artist
  pages open scrolled up.
- **Search**: cancelling an empty search returns to the previous tab at the
  top instead of leaving an empty Search tab.

### Fixed

- Picking an artist from the native menu now opens that artist's page instead
  of falling back to the first page.
- The green "update installed" banner no longer overflows the QAM edge.
- Exact track durations and consistent Album/Artist labels.

### Packaging

- The release ZIP now wraps everything in a `SpotiDeck/` folder, so Decky's
  **Developer → Install from URL** works, and it includes `updater.py` for
  self-updates.
