import { callable } from "@decky/api";

export interface SpotifyStatus {
  connected: boolean;
  connecting: boolean;
  playing: boolean;
  title: string;
  artist: string;
  album: string;
  artUrl: string;
  trackId: string;
  duration: number; // ms
  position: number; // ms
  volume: number; // 0..1
  canSeek: boolean;
  canControl: boolean;
  shuffle: boolean;
  loopStatus: string;
  rate: number;
  liked: boolean | null; // null = unknown (Spotify started without CDP)
  canLike: boolean;
}

export const EMPTY_STATUS: SpotifyStatus = {
  connected: false,
  connecting: false,
  playing: false,
  title: "",
  artist: "",
  album: "",
  artUrl: "",
  trackId: "",
  duration: 0,
  position: 0,
  volume: 1,
  canSeek: false,
  canControl: false,
  shuffle: false,
  loopStatus: "None",
  rate: 1,
  liked: null,
  canLike: false,
};

// Backend methods (names must match the Plugin class in main.py)
export const getStatus = callable<[], SpotifyStatus>("get_status");
export const play = callable<[], boolean>("play");
export const pause = callable<[], boolean>("pause");
export const nextTrack = callable<[], boolean>("next");
export const previousTrack = callable<[], boolean>("previous");
export const setVolume = callable<[volume: number], boolean>("set_volume");
export const seek = callable<[positionMs: number], boolean>("seek");
export const toggleShuffle = callable<[], boolean | null>("toggle_shuffle");
export const toggleLike = callable<[], boolean | null>("toggle_like");
export const restartSpotify = callable<[], boolean>("restart_spotify");

/** A track waiting in Spotify's queue, used to warm the cover cache. */
export interface UpcomingTrack {
  trackId: string;
  title: string;
  artist: string;
  album: string;
  artUrl: string;
  duration: number; // ms
}

export const getUpcoming = callable<[limit: number], UpcomingTrack[]>(
  "get_upcoming"
);

// ---------------------------------------------------------------------------
// Browse (QAM search / library / recent). Data comes from the Spotify client
// itself through Spicetify/CosmosAsync (same channel as the like button).
// ---------------------------------------------------------------------------
export type BrowseKind = "track" | "artist" | "album" | "playlist" | "liked";

export interface BrowseItem {
  uri: string;
  name: string;
  sub: string;
  img: string;
  kind: BrowseKind;
  /** Total length: album/playlist duration, or the track duration. */
  durationMs?: number;
}

export interface SearchResult {
  tracks: BrowseItem[];
  artists: BrowseItem[];
  albums: BrowseItem[];
  playlists: BrowseItem[];
  error?: string;
}

export interface ArtistPage {
  name: string;
  img: string;
  sub: string;
  top: BrowseItem[];
  albums: BrowseItem[];
  error?: string;
}

export interface TrackListPage {
  name: string;
  img: string;
  sub: string;
  tracks: BrowseItem[];
  error?: string;
}

export interface LibraryPage {
  playlists: BrowseItem[];
  liked: BrowseItem | null;
  error?: string;
}

export const browseSearch = callable<[query: string], SearchResult>(
  "browse_search"
);
export const browseArtist = callable<[artistId: string], ArtistPage>(
  "browse_artist"
);
export const browseAlbum = callable<[albumId: string], TrackListPage>(
  "browse_album"
);
export const browsePlaylist = callable<[playlistId: string], TrackListPage>(
  "browse_playlist"
);
export const browseLibrary = callable<[], LibraryPage>("browse_library");
export const browseLiked = callable<[], { tracks: BrowseItem[]; error?: string }>(
  "browse_liked"
);
export const browseRecent = callable<[], { tracks: BrowseItem[]; error?: string }>(
  "browse_recent"
);
export const playUri = callable<[uri: string], boolean>("play_uri");

