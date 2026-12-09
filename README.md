# SpotiDeck

A Decky Loader plugin that integrates Spotify into the Steam Deck Gaming Mode Quick Access Menu (QAM).

## Screenshots

| Now playing | Browse | Search |
|---|---|---|
| ![Now playing](assets/screenshots/player.webp) | ![Browse](assets/screenshots/browse.webp) | ![Search](assets/screenshots/search.webp) |

> The interface inherits your active Steam theme. The red colours above come from a custom CSS Loader theme, not from SpotiDeck.

## Features

- **Auto-launch**: Automatically starts Spotify Flatpak in background when opening the plugin
- **MPRIS Control**: Full playback control via D-Bus MPRIS (Play/Pause, Next, Previous, Seek, Volume)
- **Real-time Updates**: Live track info, progress, and status via D-Bus PropertiesChanged signals
- **Native UI**: SteamOS-styled compact interface with album art, track info, progress bar, and controls
- **Album / Artist Shortcuts**: Two QAM-wide buttons under the transport controls open the current track's album or artist page (a native list menu picks the artist when there are several)
- **Audio Balance**: A second slider mixes Spotify against everything else (game, browser, system). Voice chat (Discord/Vesktop) and notification sounds are never attenuated
- **Like Button**: Like/unlike the current track (shown only when Spotify exposes it)
- **Context Menus**: **Y** on any track, album, artist or playlist row (or **More…** on album/artist pages) opens Spotify's right-click actions as a native Steam menu, including sleep timer, credits and share
- **Add to Playlist**: Check/uncheck one or more playlists (already-added state included) or create a new one from the QAM
- **GitHub Updates**: Checks the latest GitHub release and shows an **Install** button above the cover; downloads and installs it in place, then reloads the plugin
- **Spotify Language**: Follows the Spotify Flatpak language (English and French; other locales fall back to English)
- **Background Operation**: Spotify keeps running when QAM is closed
- **No Steam Integration**: Doesn't add Spotify to Steam library or create shortcuts

## Requirements

- A Linux device running Steam in **Gaming Mode** (gamescope session): SteamOS, Bazzite, ChimeraOS, HoloISO, …
- Decky Loader installed
- Spotify installed via **Flatpak** (`com.spotify.Client`) — native `.deb`/`.rpm`/AUR packages are not detected
- Spicetify (optional: theming and the like button)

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

SpotiDeck checks the latest GitHub release when the panel opens. When a newer
version exists, a green **Update vX available — Install** button appears above
the album cover. One click downloads the release ZIP, installs it over the
plugin directory, and asks Decky to reload the plugin. Reopen the Quick Access
Menu to use the new version.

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
- **Y (row)**: Open that track / album / artist / playlist's context menu (also **More…** on album and artist pages)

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