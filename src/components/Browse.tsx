import {
  FC,
  ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { DialogButton, Focusable } from "@decky/ui";
import { FaArrowLeft, FaHistory, FaPlay, FaSearch } from "react-icons/fa";
import { IoLibrary } from "react-icons/io5";
import * as api from "../api";
import { BrowseItem } from "../api";
import { formatLong } from "../format";
import { openSearchPrompt } from "./SearchPrompt";
import {
  browseCover,
  browseCoverBig,
  browseEmpty,
  browseHeader,
  browseRow,
  browseRowDur,
  browsePlayAll,
  browseRowSub,
  browseRowText,
  browseRowTitle,
  browseRowTitleLine,
  browseSectionTitle,
  browseTab,
  browseTabActive,
  browseTabs,
} from "../styles";

// ---------------------------------------------------------------------------
// QAM browsing: search, artist pages (popular tracks + discography newest
// first), albums, playlists, liked songs and recently played. Everything is
// plain Steam UI (DialogButton / TextField), so it is fully gamepad driven.
// "Rechercher" opens a small Steam modal with the on-screen keyboard; the
// query runs in the QAM behind it, so the results land in the panel.
// ---------------------------------------------------------------------------

type Tab = "recent" | "search" | "library";

type Page =
  | { kind: "root" }
  | { kind: "artist"; id: string }
  | { kind: "album"; id: string }
  | { kind: "playlist"; id: string }
  | { kind: "liked" };

// The QAM panel can be unmounted while a Steam modal is open (and the search
// result can arrive after the remount). Keep the tab, the query, the results
// and the loaded lists in a tiny external store so every mounted instance
// sees the update and the user stays on "Rechercher" with the results.
type BrowseStore = {
  tab: Tab;
  query: string;
  search: api.SearchResult | null;
  searching: boolean;
  recent: BrowseItem[] | null;
  library: api.LibraryPage | null;
};

let browseStore: BrowseStore = {
  tab: "recent",
  query: "",
  search: null,
  searching: false,
  recent: null,
  library: null,
};

// Monotonic id so a slow search cannot overwrite a newer one.
let searchSeq = 0;
// The prompt can fire the same query twice (live search + Enter); only the
// first one is sent to Spotify.
let inflightSearch = "";
const browseSubs = new Set<() => void>();

function browseSubscribe(cb: () => void): () => void {
  browseSubs.add(cb);
  return () => {
    browseSubs.delete(cb);
  };
}

function browseSnapshot(): BrowseStore {
  return browseStore;
}

function browseUpdate(patch: Partial<BrowseStore>): void {
  browseStore = { ...browseStore, ...patch };
  browseSubs.forEach((cb) => cb());
}

const Cover: FC<{ src: string; big?: boolean }> = ({ src, big }) => {
  const style = big ? browseCoverBig : browseCover;
  if (!src) {
    return <div style={style} />;
  }
  return (
    <img
      key={src}
      src={src}
      alt=""
      style={style}
      onError={(e) => {
        (e.currentTarget as HTMLImageElement).style.visibility = "hidden";
      }}
    />
  );
};

const Row: FC<{ item: BrowseItem; onSelect: (item: BrowseItem) => void }> = ({
  item,
  onSelect,
}) => {
  // Total length next to album / EP / playlist names (not on tracks/artists).
  const dur =
    item.kind === "album" || item.kind === "playlist"
      ? formatLong(item.durationMs || 0)
      : "";
  return (
    <DialogButton
      className="spotideck-row"
      style={browseRow}
      onClick={() => onSelect(item)}
    >
      <Cover src={item.img} />
      <div style={browseRowText}>
        <div style={browseRowTitleLine}>
          <div style={{ ...browseRowTitle, flex: "1 1 auto", minWidth: 0 }}>
            {item.name}
          </div>
          {dur ? <div style={browseRowDur}>{dur}</div> : null}
        </div>
        {item.sub ? <div style={browseRowSub}>{item.sub}</div> : null}
      </div>
    </DialogButton>
  );
};

const Section: FC<{
  title: string;
  items?: BrowseItem[];
  onSelect: (item: BrowseItem) => void;
}> = ({ title, items, onSelect }) => {
  if (!items || items.length === 0) {
    return null;
  }
  return (
    <div>
      <div style={browseSectionTitle}>{title}</div>
      {items.map((item, i) => (
        <Row key={`${item.uri}-${i}`} item={item} onSelect={onSelect} />
      ))}
    </div>
  );
};

const BackRow: FC<{ onClick: () => void }> = ({ onClick }) => (
  <DialogButton
    className="spotideck-row"
    style={{ ...browseRow, minHeight: "36px", marginTop: "10px" }}
    onClick={onClick}
  >
    <FaArrowLeft size={12} />
    <div style={browseRowText}>
      <div style={browseRowTitle}>Retour</div>
    </div>
  </DialogButton>
);

const Note: FC<{ text: string }> = ({ text }) => (
  <div style={browseEmpty}>{text}</div>
);

const Header: FC<{ img: string; name: string; sub: string }> = ({
  img,
  name,
  sub,
}) => (
  <div style={browseHeader}>
    <Cover src={img} big />
    <div style={browseRowText}>
      <div style={{ ...browseRowTitle, fontSize: "15px", lineHeight: "19px" }}>
        {name}
      </div>
      {sub ? <div style={browseRowSub}>{sub}</div> : null}
    </div>
  </div>
);

const PlayAll: FC<{ uri: string }> = ({ uri }) => (
  <DialogButton
    className="spotideck-row"
    style={browsePlayAll}
    onClick={() => api.playUri(uri)}
  >
    <FaPlay size={11} />
    <div style={browseRowText}>
      <div style={{ ...browseRowTitle, fontSize: "11px", lineHeight: "14px" }}>
        Tout lire
      </div>
    </div>
  </DialogButton>
);

const TABS: { id: Tab; label: string; icon: ReactNode }[] = [
  { id: "recent", label: "Récents", icon: <FaHistory size={11} /> },
  { id: "search", label: "Rechercher", icon: <FaSearch size={11} /> },
  { id: "library", label: "Bibliothèque", icon: <IoLibrary size={12} /> },
];

export const Browse: FC = () => {
  const { tab, query, search, searching, recent, library } =
    useSyncExternalStore(browseSubscribe, browseSnapshot);
  const [page, setPage] = useState<Page>({ kind: "root" });
  const [artistPage, setArtistPage] = useState<api.ArtistPage | null>(null);
  const [listPage, setListPage] = useState<api.TrackListPage | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const seqRef = useRef<Record<string, number>>({});

  const setTab = useCallback((next: Tab) => {
    // An empty cache means Spotify answered while it was still starting:
    // re-clicking the tab forces a fresh load instead of showing nothing.
    if (next === "recent" && browseStore.recent?.length === 0) {
      browseUpdate({ tab: next, recent: null });
      return;
    }
    browseUpdate({ tab: next });
  }, []);
  const setQuery = useCallback((next: string) => browseUpdate({ query: next }), []);
  const setRecent = useCallback(
    (next: BrowseItem[] | null) => browseUpdate({ recent: next }),
    []
  );
  const setLibrary = useCallback(
    (next: api.LibraryPage | null) => browseUpdate({ library: next }),
    []
  );

  // One sequence per channel: a search no longer cancels the recents/library
  // load (and vice versa), which used to leave a tab stuck on "Chargement…".
  const run = useCallback(
    async <T,>(fn: () => Promise<T>, channel = "default"): Promise<T | null> => {
      const id = (seqRef.current[channel] =
        (seqRef.current[channel] || 0) + 1);
      setLoading(true);
      setError("");
      const once = async (): Promise<T | null> => {
        try {
          return await fn();
        } catch (e) {
          return null;
        }
      };
      let res = await once();
      let err = (res as { error?: string } | null)?.error;
      // Spotify/Spicetify can still be injecting just after a launch; one
      // automatic retry avoids a permanent "Spotify ne répond pas" note.
      if (
        res === null ||
        err === "cdp" ||
        err === "no-spicetify" ||
        err === "search-failed"
      ) {
        await new Promise((r) => window.setTimeout(r, 1500));
        if (id !== seqRef.current[channel]) {
          return null;
        }
        res = await once();
        err = (res as { error?: string } | null)?.error;
      }
      if (id !== seqRef.current[channel]) {
        return null;
      }
      if (res === null) {
        setError("Impossible de joindre Spotify.");
      } else if (err) {
        setError(
          err === "cdp" || err === "no-spicetify"
            ? "Spotify ne répond pas (CDP/Spicetify). Relance Spotify."
            : err === "logged-out"
            ? "Spotify n'est pas connecté : ouvre Spotify et reconnecte-toi."
            : err === "search-failed"
            ? "La recherche Spotify a échoué, réessaie."
            : err
        );
      }
      setLoading(false);
      return res;
    },
    []
  );

  const doSearch = useCallback(
    (q: string) => {
      const term = q.trim();
      if (!term) {
        return;
      }
      if (inflightSearch === term) {
        return;
      }
      inflightSearch = term;
      const my = ++searchSeq;
      setTab("search");
      setPage({ kind: "root" });
      setQuery(term);
      browseUpdate({ search: null, searching: true });
      run(() => api.browseSearch(term), "search").then((res) => {
        if (inflightSearch === term) {
          inflightSearch = "";
        }
        if (my !== searchSeq) {
          return;
        }
        browseUpdate({
          search: res && !res.error ? res : null,
          searching: false,
        });
      });
    },
    [run, setTab, setQuery]
  );

  // Library / recent are loaded the first time their tab is opened. If
  // Spotify was still starting (Spicetify injecting), retry a couple of times
  // instead of leaving the tab empty until the user switches tabs.
  useEffect(() => {
    let cancelled = false;
    let timer = 0;

    const loadRecent = (attempt: number) => {
      run(() => api.browseRecent(), "recent").then((res) => {
        if (cancelled) {
          return;
        }
        const tracks = res && !res.error ? res.tracks || [] : null;
        if (tracks && tracks.length > 0) {
          setRecent(tracks);
        } else if (attempt < 2) {
          // Right after Spotify starts the API can answer with an empty list
          // before it is ready: retry instead of caching "nothing".
          timer = window.setTimeout(() => loadRecent(attempt + 1), 2500);
        } else {
          setRecent(tracks || []);
        }
      });
    };
    const loadLibrary = (attempt: number) => {
      run(() => api.browseLibrary(), "library").then((res) => {
        if (cancelled) {
          return;
        }
        if (res && !res.error) {
          setLibrary(res);
        } else if (attempt < 2) {
          timer = window.setTimeout(() => loadLibrary(attempt + 1), 3000);
        }
      });
    };

    if (tab === "library" && !library) {
      loadLibrary(0);
    } else if (tab === "recent" && !recent) {
      loadRecent(0);
    }
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [tab, library, recent, run, setLibrary, setRecent]);

  // Artist / album / playlist / liked pages.
  useEffect(() => {
    if (page.kind === "artist") {
      setArtistPage(null);
      run(() => api.browseArtist(page.id), "artist").then((res) => {
        if (res) {
          setArtistPage(res);
        }
      });
    } else if (page.kind === "album") {
      setListPage(null);
      run(() => api.browseAlbum(page.id), "album").then((res) => {
        if (res) {
          setListPage(res);
        }
      });
    } else if (page.kind === "playlist") {
      setListPage(null);
      run(() => api.browsePlaylist(page.id), "playlist").then((res) => {
        if (res) {
          setListPage(res);
        }
      });
    } else if (page.kind === "liked") {
      setListPage(null);
      run(() => api.browseLiked(), "liked").then((res) => {
        if (res) {
          setListPage({
            name: "Titres likés",
            img: "",
            sub: `${(res.tracks || []).length} titres`,
            tracks: res.tracks || [],
          });
        }
      });
    }
  }, [page, run]);

  const openItem = useCallback((item: BrowseItem) => {
    const id = item.uri.split(":").pop() || "";
    if (item.kind === "track") {
      api.playUri(item.uri);
    } else if (item.kind === "artist") {
      setPage({ kind: "artist", id });
    } else if (item.kind === "album") {
      setPage({ kind: "album", id });
    } else if (item.kind === "playlist") {
      setPage({ kind: "playlist", id });
    } else if (item.kind === "liked") {
      setPage({ kind: "liked" });
    }
  }, []);

  const back = useCallback(() => setPage({ kind: "root" }), []);

  const loadingText = loading ? "Chargement…" : "Rien à afficher";

  return (
    <div>
      {/* Steam's focus style is a light grey; the user wants pure white. */}
      <style>{`
        .spotideck-row.gpfocus,
        .spotideck-row.gpfocuswithin {
          background: #ffffff !important;
          color: #000000 !important;
        }
      `}</style>
      <Focusable flow-children="row" style={browseTabs}>
        {TABS.map(({ id, label, icon }) => (
          <DialogButton
            key={id}
            style={tab === id ? browseTabActive : browseTab}
            onClick={() => {
              setTab(id);
              setPage({ kind: "root" });
              if (id === "search") {
                openSearchPrompt(query, doSearch, doSearch);
              }
            }}
          >
            {icon}
            <span>{label}</span>
          </DialogButton>
        ))}
      </Focusable>

      {page.kind === "root" && tab === "search" && (
        <>
          {search ? (
            <>
              <Section
                title="Artistes"
                items={search.artists}
                onSelect={openItem}
              />
              <Section title="Titres" items={search.tracks} onSelect={openItem} />
              <Section title="Albums" items={search.albums} onSelect={openItem} />
              <Section
                title="Playlists"
                items={search.playlists}
                onSelect={openItem}
              />
              {!loading && !error && !search.tracks?.length &&
                !search.artists?.length && !search.albums?.length &&
                !search.playlists?.length && <Note text="Aucun résultat" />}
            </>
          ) : (
            <Note
              text={
                searching || loading
                  ? "Chargement…"
                  : error
                  ? error
                  : query
                  ? `Aucun résultat pour « ${query} »`
                  : "Appuie sur Rechercher pour chercher un titre, un artiste, un album…"
              }
            />
          )}
        </>
      )}

      {page.kind === "root" && tab === "library" && (
        <>
          {library ? (
            <>
              {library.liked && (
                <Section
                  title="Ma musique"
                  items={[library.liked]}
                  onSelect={openItem}
                />
              )}
              <Section
                title="Playlists"
                items={library.playlists}
                onSelect={openItem}
              />
            </>
          ) : (
            <Note text={loadingText} />
          )}
        </>
      )}

      {page.kind === "root" && tab === "recent" && (
        <>
          {recent ? (
            recent.length > 0 ? (
              <Section
                title="Écoutés récemment"
                items={recent}
                onSelect={openItem}
              />
            ) : (
              <Note text="Aucun titre récent" />
            )
          ) : (
            <Note text="Chargement…" />
          )}
        </>
      )}

      {page.kind === "artist" && (
        <>
          <BackRow onClick={back} />
          {artistPage ? (
            <>
              <Header
                img={artistPage.img}
                name={artistPage.name}
                sub={artistPage.sub}
              />
              <PlayAll uri={`spotify:artist:${page.id}`} />
              <Section
                title="Titres populaires"
                items={artistPage.top}
                onSelect={openItem}
              />
              <Section
                title="Discographie"
                items={artistPage.albums}
                onSelect={openItem}
              />
            </>
          ) : (
            <Note text={loadingText} />
          )}
        </>
      )}

      {(page.kind === "album" ||
        page.kind === "playlist" ||
        page.kind === "liked") && (
        <>
          <BackRow onClick={back} />
          {listPage ? (
            <>
              <Header img={listPage.img} name={listPage.name} sub={listPage.sub} />
              <PlayAll
                uri={
                  page.kind === "liked"
                    ? "spotify:collection:tracks"
                    : `spotify:${page.kind}:${page.id}`
                }
              />
              <Section
                title="Titres"
                items={listPage.tracks}
                onSelect={openItem}
              />
            </>
          ) : (
            <Note text={loadingText} />
          )}
        </>
      )}

      {error ? <Note text={error} /> : null}
    </div>
  );
};
