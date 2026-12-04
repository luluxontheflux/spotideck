# Changelog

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
