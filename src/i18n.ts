import { useSyncExternalStore } from "react";
import * as api from "./api";

// ---------------------------------------------------------------------------
// Tiny i18n layer.
//
// The plugin follows the language of the Spotify Flatpak (read from
// Spicetify.Locale by the backend), not Steam's language: the QAM sits right
// next to Spotify's own UI, so both should speak the same language. Only
// English and French are translated; every other locale falls back to English.
// ---------------------------------------------------------------------------

const en = {
  // Panel / connection state
  backendDownTitle: "SpotiDeck backend not responding",
  backendDownBody: "Check the Decky logs (plugin_loader), then retry.",
  retry: "Retry",
  spotifyNotStarted: "Spotify did not start",
  spotifyNotStartedBody:
    "Check that the Spotify Flatpak is installed, then retry.",
  restartSpotify: "Restart Spotify",
  startingSpotify: "Starting Spotify…",
  connectingSpotify: "Connecting to Spotify…",
  startsAutomatically: "Spotify starts automatically in the background",
  volume: "Volume",
  mix: "Balance",
  mixGame: "Game",
  mixSpotify: "Spotify",
  nothingPlaying: "Nothing playing",
  more: "More…",
  menuMore: "More…",
  menuFailed: "Couldn't load this menu.",
  actionFailed: "This action failed.",
  copied: "Copied!",
  copyLink: "Copy Link",
  copyUri: "Copy Spotify URI",
  embedCode: "Embed code",
  share: "Share",
  sleepTimer: "Sleep timer",
  sleepOff: "Turn off timer",
  sleepEndTrack: "End of track",
  sleepMinutes: "{n} minutes",
  sleepHour: "1 hour",
  sleepSet: "Sleep timer set.",
  sleepOffDone: "Sleep timer off.",
  credits: "Credits",
  report: "Report",
  shareWhatsApp: "WhatsApp",
  shareTwitter: "X",
  shareFacebook: "Facebook",
  shareTelegram: "Telegram",
  shareReddit: "Reddit",
  shareGmail: "Gmail",
  albumArt: "Album art",

  // Updates
  updateAvailable: "Update {version} available",
  updateInstall: "Install",
  updateInstalling: "Downloading and installing…",
  updateInstalled: "Update installed — reopen the menu",
  updateFailed: "Update failed",
  updateRetry: "Try again",
  autoUpdate: "Automatic updates",
  autoUpdateDesc:
    "Install new releases when the panel opens, without pressing Install.",

  // Browse
  back: "Back",
  playAll: "Play all",
  album: "Album",
  artist: "Artist",
  pageAlbum: "Album page",
  pageArtist: "Artist page",
  tabRecent: "Recent",
  tabSearch: "Search",
  tabLibrary: "Library",
  cannotReachSpotify: "Can't reach Spotify.",
  spotifyNotResponding:
    "Spotify isn't responding (CDP/Spicetify). Restart Spotify.",
  spotifyLoggedOut: "Spotify is not signed in: open Spotify and sign in again.",
  searchFailed: "Spotify search failed, try again.",
  loading: "Loading…",
  nothingToShow: "Nothing to show",
  sectionArtists: "Artists",
  sectionTracks: "Tracks",
  sectionAlbums: "Albums",
  sectionPlaylists: "Playlists",
  sectionMyMusic: "My music",
  sectionRecent: "Recently played",
  sectionTopTracks: "Popular tracks",
  sectionDiscography: "Discography",
  noResults: "No results",
  noResultsFor: "No results for “{query}”",
  searchHint: "Press Search to look for a track, artist, album…",
  noRecent: "No recent tracks",
  likedTracks: "Liked songs",
  trackCount: "{n} tracks",

  // Search prompt
  searchPlaceholder: "Artist, track, album…",
  searchAction: "Search",
  searchTitle: "Search",

  // Playlist picker
  unknownTrack: "Unknown track",
  newPlaylist: "New playlist",
  createAndAdd: "Create it and add this track",
  creating: "Creating…",
  playlists: "Playlists",
  checking: "Checking…",
  readOnly: "Read-only",
  removing: "Removing…",
  adding: "Adding…",
  alreadyIn: "Already in this playlist",
  addToThis: "Add to this playlist",
  noPlaylists: "No playlists yet. Create one just above.",
  done: "Done",
  addedTo: "Added to “{name}”",
  removedFrom: "Removed from “{name}”",
  addFailed: "Couldn't add the track.",
  removeFailed: "Couldn't remove the track.",
  loadPlaylistsFailed: "Couldn't load your playlists.",
  createFailed: "Spotify couldn't create the playlist.",
  badTrack: "This track can't be added to a playlist.",
  badPlaylist: "That playlist isn't valid.",
  badName: "Choose a name for the playlist.",
  playlistCreatedAdded: "“{name}” created and track added.",
  playlistCreatedAddFailed: "“{name}” created, but adding the track failed.",
  playlistCreated: "“{name}” created.",
  createTitle: "New playlist",
  createPlaceholder: "Playlist name",
  createSubmit: "Create",
};

type Key = keyof typeof en;

const fr: Record<Key, string> = {
  backendDownTitle: "Le backend SpotiDeck ne répond pas",
  backendDownBody: "Vérifie les logs Decky (plugin_loader), puis réessaie.",
  retry: "Réessayer",
  spotifyNotStarted: "Spotify n'a pas démarré",
  spotifyNotStartedBody:
    "Vérifie que le Flatpak Spotify est installé, puis réessaie.",
  restartSpotify: "Relancer Spotify",
  startingSpotify: "Démarrage de Spotify…",
  connectingSpotify: "Connexion à Spotify…",
  startsAutomatically: "Spotify démarre automatiquement en arrière-plan",
  volume: "Volume",
  mix: "Équilibre",
  mixGame: "Jeu",
  mixSpotify: "Spotify",
  nothingPlaying: "Aucune lecture en cours",
  albumArt: "Pochette d'album",
  more: "Plus…",
  menuMore: "Plus…",
  menuFailed: "Impossible de charger ce menu.",
  actionFailed: "Cette action a échoué.",
  copied: "Copié !",
  copyLink: "Copier le lien",
  copyUri: "Copier l'URI Spotify",
  embedCode: "Code d'intégration",
  share: "Partager",
  sleepTimer: "Minuteur de lecture",
  sleepOff: "Désactiver le minuteur",
  sleepEndTrack: "Fin du morceau",
  sleepMinutes: "{n} minutes",
  sleepHour: "1 heure",
  sleepSet: "Minuteur réglé.",
  sleepOffDone: "Minuteur désactivé.",
  credits: "Crédits",
  report: "Signaler",
  shareWhatsApp: "WhatsApp",
  shareTwitter: "X",
  shareFacebook: "Facebook",
  shareTelegram: "Telegram",
  shareReddit: "Reddit",
  shareGmail: "Gmail",

  // Updates
  updateAvailable: "Mise à jour {version} disponible",
  updateInstall: "Installer",
  updateInstalling: "Téléchargement et installation…",
  updateInstalled: "Mise à jour installée — rouvre le menu",
  updateFailed: "Échec de la mise à jour",
  updateRetry: "Réessayer",
  autoUpdate: "Mises à jour automatiques",
  autoUpdateDesc:
    "Installer les nouvelles versions à l'ouverture du panneau, sans cliquer sur Installer.",

  back: "Retour",
  playAll: "Tout lire",
  album: "Album",
  artist: "Artiste",
  pageAlbum: "Page album",
  pageArtist: "Page artiste",
  tabRecent: "Récents",
  tabSearch: "Rechercher",
  tabLibrary: "Bibliothèque",
  cannotReachSpotify: "Impossible de joindre Spotify.",
  spotifyNotResponding:
    "Spotify ne répond pas (CDP/Spicetify). Relance Spotify.",
  spotifyLoggedOut:
    "Spotify n'est pas connecté : ouvre Spotify et reconnecte-toi.",
  searchFailed: "La recherche Spotify a échoué, réessaie.",
  loading: "Chargement…",
  nothingToShow: "Rien à afficher",
  sectionArtists: "Artistes",
  sectionTracks: "Titres",
  sectionAlbums: "Albums",
  sectionPlaylists: "Playlists",
  sectionMyMusic: "Ma musique",
  sectionRecent: "Écoutés récemment",
  sectionTopTracks: "Titres populaires",
  sectionDiscography: "Discographie",
  noResults: "Aucun résultat",
  noResultsFor: "Aucun résultat pour « {query} »",
  searchHint:
    "Appuie sur Rechercher pour chercher un titre, un artiste, un album…",
  noRecent: "Aucun titre récent",
  likedTracks: "Titres likés",
  trackCount: "{n} titres",

  searchPlaceholder: "Artiste, titre, album…",
  searchAction: "Chercher",
  searchTitle: "Rechercher",

  unknownTrack: "Titre inconnu",
  newPlaylist: "Nouvelle playlist",
  createAndAdd: "La créer et y ajouter ce titre",
  creating: "Création…",
  playlists: "Playlists",
  checking: "Vérification…",
  readOnly: "Lecture seule",
  removing: "Retrait…",
  adding: "Ajout…",
  alreadyIn: "Déjà dans cette playlist",
  addToThis: "Ajouter à cette playlist",
  noPlaylists: "Aucune playlist. Crées-en une juste au-dessus.",
  done: "Terminé",
  addedTo: "Ajouté à « {name} »",
  removedFrom: "Retiré de « {name} »",
  addFailed: "L'ajout a échoué.",
  removeFailed: "Le retrait a échoué.",
  loadPlaylistsFailed: "Impossible de charger tes playlists.",
  createFailed: "Spotify n'a pas pu créer la playlist.",
  badTrack: "Ce titre ne peut pas être ajouté à une playlist.",
  badPlaylist: "Cette playlist n'est pas valide.",
  badName: "Choisis un nom pour la playlist.",
  playlistCreatedAdded: "« {name} » créée et titre ajouté.",
  playlistCreatedAddFailed: "« {name} » créée, mais l'ajout a échoué.",
  playlistCreated: "« {name} » créée.",
  createTitle: "Nouvelle playlist",
  createPlaceholder: "Nom de la playlist",
  createSubmit: "Créer",
};

const dictionaries: Record<Lang, Record<Key, string>> = { en, fr };

export type Lang = "en" | "fr";

let lang: Lang = "en";
const subs = new Set<() => void>();

function normalize(raw: string | undefined): Lang {
  return /^fr\b/i.test(raw || "") ? "fr" : "en";
}

export function getLang(): Lang {
  return lang;
}

export function setLang(raw: string | undefined): void {
  const next = normalize(raw);
  if (next === lang) {
    return;
  }
  lang = next;
  subs.forEach((cb) => cb());
}

/** Translate one key. `{name}` placeholders are replaced from `vars`. */
export function t(key: Key, vars?: Record<string, string | number>): string {
  let text = dictionaries[lang][key] ?? en[key] ?? key;
  if (vars) {
    for (const [name, value] of Object.entries(vars)) {
      text = text.split(`{${name}}`).join(String(value));
    }
  }
  return text;
}

function subscribe(cb: () => void): () => void {
  subs.add(cb);
  return () => {
    subs.delete(cb);
  };
}

function snapshot(): Lang {
  return lang;
}

/** Re-render the calling component when the Spotify language changes. */
export function useLang(): Lang {
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}

let localeLoaded = false;
let localePromise: Promise<void> | null = null;
let localeTimer = 0;
let localeAttempt = 0;

/**
 * Read Spotify's locale. The plugin can load before Spicetify has injected
 * Locale, so a failed/fallback answer is retried a few times instead of
 * sticking to English for the whole session.
 */
export function refreshLocale(attempt = 0): Promise<void> {
  if (localePromise) {
    return localePromise;
  }
  localeAttempt = attempt;
  localePromise = api
    .getLocale()
    .then((res) => {
      // `known:false` means Spotify was not ready and the backend answered
      // with the English fallback: keep the current language and try again.
      if (res?.locale && res.known !== false) {
        setLang(res.locale);
        localeLoaded = true;
        if (localeTimer) {
          window.clearTimeout(localeTimer);
          localeTimer = 0;
        }
        return;
      }
      scheduleLocaleRetry();
    })
    .catch(() => {
      scheduleLocaleRetry();
    })
    .finally(() => {
      localePromise = null;
    });
  return localePromise;
}

function scheduleLocaleRetry(): void {
  if (localeLoaded || localeTimer || localeAttempt >= 6) {
    return;
  }
  localeTimer = window.setTimeout(() => {
    localeTimer = 0;
    refreshLocale(localeAttempt + 1);
  }, 2500);
}
