# SpotiDeck

A Decky Loader plugin that integrates Spotify into the Steam Deck Gaming Mode Quick Access Menu (QAM).

## Features

- **Auto-launch**: Automatically starts Spotify Flatpak in background when opening the plugin
- **MPRIS Control**: Full playback control via D-Bus MPRIS (Play/Pause, Next, Previous, Seek, Volume)
- **Real-time Updates**: Live track info, progress, and status via D-Bus PropertiesChanged signals
- **Native UI**: SteamOS-styled compact interface with album art, track info, progress bar, and controls
- **Extend Button**: Open full Spotify window from QAM
- **Background Operation**: Spotify keeps running when QAM is closed
- **No Steam Integration**: Doesn't add Spotify to Steam library or create shortcuts

## Requirements

- Steam Deck (OLED or LCD)
- SteamOS Gaming Mode
- Decky Loader installed
- Spotify installed via Flatpak (`com.spotify.Client`)
- Spicetify (optional, for theming)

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

## Usage

1. Open Quick Access Menu (Steam + ... button)
2. Navigate to Decky plugins → SpotiDeck
3. Spotify will auto-launch in background if not running
4. Control playback directly from the QAM panel
5. Click "Open Spotify" to show the full Spotify window with your Spicetify theme

## Controls

- **Play/Pause**: Toggle playback
- **Previous/Next**: Skip tracks
- **Progress Bar**: Click/drag to seek (keyboard: ←/→ for 5% steps)
- **Volume**: Slider + mute button
- **Shuffle**: Toggle shuffle mode
- **Loop**: Cycle Off → Playlist → Track
- **Extend**: Open full Spotify window

## Architecture

- **Frontend**: TypeScript + React + @decky/ui
- **Backend**: Python + dbus-next (async D-Bus)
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

**Extend button doesn't work:**
- Gamescope/Wayland limitations may prevent window focus
- Use Steam+Tab to switch to Spotify manually

## License

MIT License - see LICENSE file for details.

## Credits

- [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader)
- [decky-frontend-lib](https://github.com/SteamDeckHomebrew/decky-frontend-lib)
- [Steamcord](https://github.com/Necrosiak/Steamcord) - inspiration for background app management
- [MusicControl](https://github.com/mirobouma/MusicControl) - MPRIS implementation reference
- [dbus-next](https://github.com/dbus-next/dbus-next) - async D-Bus library