# SpotiDeck

A Decky Loader plugin that integrates Spotify into the Steam Deck Gaming Mode Quick Access Menu (QAM).

## Screenshots

| Now playing | Browse | Search |
|---|---|---|
| ![Now playing](assets/screenshots/player.webp) | ![Browse](assets/screenshots/browse.webp) | ![Search](assets/screenshots/search.webp) |

> The interface inherits your active Steam theme. The red colours above come from a custom CSS Loader theme, not from SpotiDeck.

## Features

**Playback**
- Full MPRIS control (play/pause, previous/next, seek, volume) with live track info, progress and album art from D-Bus signals
- Shuffle and like/unlike that reflect Spotify's real state
- Auto-launches the Spotify Flatpak in the background; playback keeps going when the QAM closes
- Now-playing popup with the album cover softly blurred behind the title

**Audio balance**
- A second slider under Volume mixes Spotify against everything else (game, browser, system), with live percentages
- Attenuation only, so nothing can clip: centred both sides play at 100%, moving the slider attenuates one side
- Voice chat (Discord/Vesktop/Steamcord) and notification/UI sounds are never touched
- The level is remembered across restarts, re-applied to new streams, and restored when the plugin unloads

**Browse**
- Recent, Search and Library tabs, with album, artist and playlist pages (artwork and **Play all** included)
- Multi-artist display everywhere, plus a native artist picker for the current track's Album/Artist shortcuts

**Spotify context menus**
- **X** on any track, album, artist or playlist row (or **More…** on album/artist pages) opens Spotify's right-click actions as a native Steam menu
- Add to playlist (a whole album at once, skipping tracks already in it), like/save, add to queue, hide/show in this album or playlist, exclude from the taste profile, download, follow/unfollow, don't play this artist, report
- **Sleep timer** (5/10/15/30/45 min, 1 hour, end of track, off), **view credits** and **share** (copy link/URI/embed, WhatsApp, X (Twitter), Facebook, Telegram, Reddit, Gmail)
- Labels and toggle states follow Spotify's language (English or French)

**Playlists**
- Check/uncheck a track in your playlists, with already-added state, or create a new playlist without leaving the QAM
- Works for a single track or for a whole album

**Updates & integration**
- Self-updates from GitHub releases: an **Install** button downloads the official ZIP, validates it, installs it and reloads the plugin
- **Automatic updates** switch at the bottom of the Browse tabs (on by default): new releases install when the panel opens, and the choice is stored across restarts
- Follows the Spotify Flatpak language and inherits the active Steam theme
- No Steam integration: no shortcut, no library entry

## Requirements

- A Linux device running Steam in **Gaming Mode** (gamescope session): SteamOS, Bazzite, ChimeraOS, HoloISO, …
- Decky Loader installed
- Spotify installed via **Flatpak** (`com.spotify.Client`) — native `.deb`/`.rpm`/AUR packages are not detected
- Spicetify (injected into Spotify; required for Browse, the like button and the context menus — playback, volume and audio balance work without it)

Tested on a Steam Deck OLED. Other gamescope-based setups should work but are untested — reports are welcome. Windows is not supported (Decky Loader is Linux-only).

## Installation

### Manual Installation (Developer Mode)

1. Enable **Developer Mode** in Decky → General settings
2. Go to **Developer** in Decky settings
3. Install from URL: `https://github.com/luluxontheflux/spotideck/releases/latest/download/spotideck.zip`

### From Source

```bash
git clone https://github.com/luluxontheflux/spotideck
cd spotideck
bun install
bun run build
./install.sh   # copies the plugin into ~/homebrew/plugins and restarts Decky
```

## Updates

SpotiDeck checks the latest GitHub release when the panel opens. With
**Automatic updates** on (the switch at the bottom of the Recent, Search and
Library tabs, on by default), a newer release is downloaded, validated,
installed and loaded as soon as the check returns. Turn the switch off to get
the manual flow instead: a green **Update vX available — Install** button
appears above the album cover. The choice is stored in Decky's plugin settings
and survives restarts and plugin updates.

The check is cached for one hour and stays silent when offline or when GitHub
cannot be reached.

## Usage

1. Open Quick Access Menu (Steam + ... button)
2. Navigate to Decky plugins → SpotiDeck
3. Spotify will auto-launch in background if not running
4. Control playback directly from the QAM panel

## Controls

- **Play/Pause**: Toggle playback
- **Previous/Next**: Skip tracks
- **Progress Bar**: Click/drag to seek (keyboard: ←/→ for 5% steps)
- **Volume**: Slider
- **Balance**: Game ↔ Spotify slider (left favours the game, right favours Spotify; centred = untouched). Applies to PipeWire playback streams, excludes voice chat and UI sounds
- **Shuffle**: Toggle shuffle mode (a dot under the icon means it's on)
- **Like**: Like/unlike the current track — appears only when the state is available
- **X (row)**: Open that track / album / artist / playlist's context menu (also **More…** on album and artist pages)

## Architecture

- **Frontend**: TypeScript + React + @decky/ui
- **Backend**: Python (standard library only, D-Bus over a Unix socket)
- **Communication**: Decky `callPluginMethod` + D-Bus `PropertiesChanged` events
- **Process Management**: Flatpak spawn with headless flags

## Development

```bash
# Install dependencies
bun install

# Production build
bun run build

# Rebuild on change
bun run watch

# Type checking
bun run typecheck
```

## Configuration

Settings are stored in Decky's plugin settings:
- Auto-start: Always enabled (launches Spotify when plugin opens)

## Troubleshooting

**Spotify not detected:**
- Ensure Spotify Flatpak is installed: `flatpak install flathub com.spotify.Client`
- Check D-Bus: `dbus-send --session --dest=org.mpris.MediaPlayer2.spotify --print-reply /org/mpris/MediaPlayer2 org.freedesktop.DBus.Properties.Get string:org.mpris.MediaPlayer2.Player string:PlaybackStatus`

**No audio:**
- Check PipeWire/PulseAudio is running
- Verify Spotify output device in pavucontrol

**Like button missing:**
- The like state comes from Spotify's own UI via Spicetify/DevTools
- Without it, the button is simply hidden — playback still works normally

## AI disclosure

Parts of this plugin were written with the help of an AI assistant
(**DeepSeek V4.1 Flash**, through OpenCode). I'm stating it openly so that
users, contributors and reviewers know exactly what they are getting.

Every feature was tested by me on a Steam Deck OLED, and I remain responsible
for the code, its behaviour and its maintenance.

## License

MIT License - see LICENSE file for details.

## Credits

- [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader)
- [decky-frontend-lib](https://github.com/SteamDeckHomebrew/decky-frontend-lib)
- [Steamcord](https://github.com/Necrosiak/Steamcord) - inspiration for background app management
- [MusicControl](https://github.com/mirobouma/MusicControl) - MPRIS implementation reference
- [DeepSeek V4.1 Flash](https://deepseek.com) - AI assistant used during development (see [AI disclosure](#ai-disclosure))