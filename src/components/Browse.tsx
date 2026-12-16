import {
  FC,
  ReactNode,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { DialogButton, Focusable, ToggleField } from "@decky/ui";
import {
  FaArrowLeft,
  FaEllipsisH,
  FaHistory,
  FaPlay,
  FaSearch,
} from "react-icons/fa";
import { IoLibrary } from "react-icons/io5";
import * as api from "../api";
import { BrowseItem } from "../api";
import { formatTime } from "../format";
import { t, useLang } from "../i18n";
import {
  anchorOf,
  openItemMenu,
  openPageMenu,
  setBrowseNavigator,
} from "./ItemMenu";
import { openSearchPrompt } from "./SearchPrompt";
import {
  browseBack,
  browseCover,
  browseCoverBig,
  browseEmpty,
  browseHeader,
  browsePageActions,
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
  browseFooter,
} from "../styles";

// ---------------------------------------------------------------------------
// QAM browsing: search, artist pages (popular tracks + discography newest
// first), albums, playlists, liked songs and recently played. Everything is
// plain Steam UI (DialogButton / TextField), so it is fully gamepad driven.
// "Rechercher" opens a small Steam modal with the on-screen keyboard; the
// query runs in the QAM behind it, so the results land in the panel.
// ---------------------------------------------------------------------------

type Tab = "recent" | "search" | "library";

export type BrowsePage =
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
  // Tab to return to when the search prompt is dismissed empty.
  prevTab: Tab;
  page: BrowsePage;
  query: string;
  search: api.SearchResult | null;
  searching: boolean;
  recent: BrowseItem[] | null;
  library: api.LibraryPage | null;
  resetSeq: number;
  /** Bumped when the panel should scroll back to the very top. */
  topSeq: number;
};

let browseStore: BrowseStore = {
  tab: "recent",
  prevTab: "recent",
  page: { kind: "root" },
  query: "",
  search: null,
  searching: false,
  recent: null,
  library: null,
  resetSeq: 0,
  topSeq: 0,
};

// Monotonic id so a slow search cannot overwrite a newer one.
let searchSeq = 0;
// The prompt can fire the same query twice (live search + Enter); only the
// first one is sent to Spotify.
let inflightSearch = "";
// Last topSeq handled, kept outside React so a remount (Steam modal) does not
// replay an old scroll request.
let lastTopHandled = 0;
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

/** Back to the first page: Recent tab, root list, no opened album/playlist. */
export function resetBrowseView(): void {
  // Drop an in-flight search too: its result must not repopulate the tab
  // after the reset.
  searchSeq++;
  inflightSearch = "";
  browseUpdate({
    tab: "recent",
    prevTab: "recent",
    page: { kind: "root" },
    query: "",
    search: null,
    searching: false,
    resetSeq: browseStore.resetSeq + 1,
    topSeq: browseStore.topSeq + 1,
  });
}

/** Open an album / artist / playlist page from outside the browse tabs. */
export function openBrowsePage(page: BrowsePage): void {
  browseUpdate({ page });
}

// "Go to artist" / "Go to album" from the context menu.
setBrowseNavigator((page) => openBrowsePage(page));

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

const Row: FC<{
  item: BrowseItem;
  onSelect: (item: BrowseItem) => void;
  context?: string;
}> = ({ item, onSelect, context }) => {
  // Exact length on the right: track time, or album/playlist total.
  const dur =
    item.kind !== "artist" && item.durationMs
      ? formatTime(item.durationMs)
      : "";
  const hasMenu = item.kind !== "liked";
  const more = (anchor?: HTMLElement) => {
    if (!hasMenu) {
      return;
    }
    openItemMenu(
      item.uri,
      {
        kind: item.kind,
        id: item.uri.split(":").pop() || "",
        title: item.name,
        artist: item.kind === "track" ? item.sub : "",
        album: item.kind === "track" ? item.sub : item.name,
        artUrl: item.img,
      },
      context || "",
      anchor
    );
  };
  return (
    <DialogButton
      className="spotideck-row"
      style={browseRow}
      onClick={() => onSelect(item)}
      onSecondaryButton={(evt) => more(anchorOf(evt))}
      onSecondaryActionDescription={hasMenu ? t("more") : undefined}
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
  context?: string;
}> = ({ title, items, onSelect, context }) => {
  if (!items || items.length === 0) {
    return null;
  }
  return (
    <div>
      <div style={browseSectionTitle}>{title}</div>
      {items.map((item, i) => (
        <Row
          key={`${item.uri}-${i}`}
          item={item}
          onSelect={onSelect}
          context={context}
        />
      ))}
    </div>
  );
};

// "Retour" and "Tout lire" share one row under the cover, so the page opens
// on the artwork and both actions stay reachable without scrolling back up.
const PageActions: FC<{
  uri: string;
  onBack: () => void;
  onMore?: (anchor?: HTMLElement) => void;
}> = ({ uri, onBack, onMore }) => (
  <Focusable flow-children="row" style={browsePageActions}>
    <DialogButton className="spotideck-row" style={browseBack} onClick={onBack}>
      <FaArrowLeft size={12} />
      <div style={{ ...browseRowTitle, fontSize: "11px", lineHeight: "14px" }}>
        {t("back")}
      </div>
    </DialogButton>
    <DialogButton
      className="spotideck-row"
      style={browsePlayAll}
      onClick={() => api.playUri(uri)}
    >
      <FaPlay size={11} />
      <div style={{ ...browseRowTitle, fontSize: "11px", lineHeight: "14px" }}>
        {t("playAll")}
      </div>
    </DialogButton>
    {onMore ? (
      <DialogButton
        className="spotideck-row"
        style={browsePlayAll}
        onClick={(evt) => onMore(anchorOf(evt))}
        onSecondaryButton={(evt) => onMore(anchorOf(evt))}
        onSecondaryActionDescription={t("more")}
      >
        <FaEllipsisH size={11} />
        <div
          style={{ ...browseRowTitle, fontSize: "11px", lineHeight: "14px" }}
        >
          {t("more")}
        </div>
      </DialogButton>
    ) : null}
  </Focusable>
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

const TABS: {
  id: Tab;
  label: "tabRecent" | "tabSearch" | "tabLibrary";
  icon: ReactNode;
}[] = [
  { id: "recent", label: "tabRecent", icon: <FaHistory size={11} /> },
  { id: "search", label: "tabSearch", icon: <FaSearch size={11} /> },
  { id: "library", label: "tabLibrary", icon: <IoLibrary size={12} /> },
];

export const Browse: FC = () => {
  const {
    tab,
    page,
    query,
    search,
    searching,
    recent,
    library,
    resetSeq,
    topSeq,
  } = useSyncExternalStore(browseSubscribe, browseSnapshot);
  useLang();
  const setPage = useCallback((next: BrowsePage) => {
    browseUpdate({ page: next });
  }, []);
  const rootRef = useRef<HTMLDivElement | null>(null);
  // Back (and an empty search) must land on the very top of the plugin, with
  // the cover visible, instead of keeping the previous page's scroll offset.
  const scrollToTop = useCallback(() => {
    let parent = rootRef.current?.parentElement ?? null;
    while (parent) {
      const style = getComputedStyle(parent);
      if (
        (style.overflowY === "auto" || style.overflowY === "scroll") &&
        parent.scrollHeight > parent.clientHeight + 1
      ) {
        parent.scrollTop = 0;
        return;
      }
      parent = parent.parentElement;
    }
    window.scrollTo(0, 0);
  }, []);
  // A store bump also survives the QAM remount that happens while a Steam
  // modal is open: the fresh Browse instance runs this effect on mount.
  useEffect(() => {
    if (topSeq === 0 || topSeq === lastTopHandled) {
      return;
    }
    lastTopHandled = topSeq;
    const raf = requestAnimationFrame(scrollToTop);
    return () => cancelAnimationFrame(raf);
  }, [topSeq, scrollToTop]);
  const [artistPage, setArtistPage] = useState<api.ArtistPage | null>(null);
  const [listPage, setListPage] = useState<api.TrackListPage | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  // GitHub update preference: stored by the backend next to the audio mix, so
  // it survives plugin reinstalls and is known before the panel renders.
  const [autoUpdate, setAutoUpdate] = useState<boolean | null>(null);
  useEffect(() => {
    let alive = true;
    api
      .getAutoUpdate()
      .then((res) => {
        if (alive) setAutoUpdate(!!res?.enabled);
      })
      .catch(() => {
        // The backend defaults to automatic updates; do not show "off" on a
        // transient failure.
        if (alive) setAutoUpdate(true);
      });
    return () => {
      alive = false;
    };
  }, []);
  const toggleAutoUpdate = useCallback((enabled: boolean) => {
    setAutoUpdate(enabled);
    api
      .setAutoUpdate(enabled)
      .then((res) => {
        if (res && !res.ok) setAutoUpdate(!enabled);
      })
      .catch(() => setAutoUpdate(!enabled));
  }, []);
  const seqRef = useRef<Record<string, number>>({});
  const pageTopRef = useRef<HTMLDivElement | null>(null);

  // Opening an album / playlist keeps the QAM scroll offset, which drops the
  // user at the bottom of the new page. Pin the page top to the top of the
  // scroll panel, and keep it there while the list grows (loading -> loaded):
  // otherwise the short "Loading…" frame lets the player come back and the
  // page lands a little too low.
  useLayoutEffect(() => {
    if (page.kind === "root") {
      return;
    }
    const el = pageTopRef.current;
    if (!el) {
      return;
    }
    let alive = true;
    const align = () => {
      const top = pageTopRef.current;
      if (!alive || !top) {
        return;
      }
      top.scrollIntoView({ block: "start" });
      // Steam's QAM scroll panel sometimes ignores scrollIntoView; align the
      // page top with the first scrollable ancestor as a fallback.
      let parent = top.parentElement;
      while (parent) {
        const style = getComputedStyle(parent);
        if (
          (style.overflowY === "auto" || style.overflowY === "scroll") &&
          parent.scrollHeight > parent.clientHeight + 1
        ) {
          // Decky's plugin title bar is sticky at the top of that scroll
          // panel. Without this offset the page header lands underneath it.
          let host: HTMLElement = top;
          while (host.parentElement && host.parentElement !== parent) {
            host = host.parentElement;
          }
          const base = parent.getBoundingClientRect().top;
          let sticky = 0;
          for (const el of Array.from(host.children)) {
            const s = getComputedStyle(el);
            if (s.position !== "sticky" && s.position !== "fixed") {
              continue;
            }
            const r = el.getBoundingClientRect();
            if (r.height <= 0 || r.top > base + 1 || r.bottom <= base) {
              continue;
            }
            // Decky paints the sticky plugin title on a black ::after that is
            // shorter than the element (the last pixels are a transparent
            // spacer). Align on the painted part so no previous row shows.
            const after = getComputedStyle(el, "::after");
            const painted =
              after.position === "absolute" &&
              after.top === "0px" &&
              after.backgroundColor !== "rgba(0, 0, 0, 0)" &&
              parseFloat(after.height) > 0
                ? parseFloat(after.height)
                : r.height;
            sticky = Math.max(sticky, painted);
          }
          // Keep a small breathing gap below Decky's sticky back/title bar:
          // the page header (cover/pfp) should not sit right under it.
          parent.scrollTop +=
            top.getBoundingClientRect().top - base - sticky - 12;
          break;
        }
        parent = parent.parentElement;
      }
    };
    align();
    // Two frames catch the first paint; the observer catches the data landing
    // (the list changes height after the "Loading…" placeholder).
    const raf = requestAnimationFrame(() => {
      align();
      requestAnimationFrame(align);
    });
    const observer = new ResizeObserver(align);
    observer.observe(el);
    const timer = window.setTimeout(() => observer.disconnect(), 2500);
    return () => {
      alive = false;
      cancelAnimationFrame(raf);
      observer.disconnect();
      window.clearTimeout(timer);
    };
  }, [page, listPage, artistPage]);

  // The panel asks for the first page when it is opened again. Skip the
  // initial mount: a page can be opened *before* this component remounts
  // (picking an artist from the native menu), and resetting here would throw
  // that page away. resetBrowseView() already stores the root page itself.
  const lastResetSeq = useRef(resetSeq);
  useEffect(() => {
    if (resetSeq === lastResetSeq.current) {
      return;
    }
    lastResetSeq.current = resetSeq;
    setPage({ kind: "root" });
    setArtistPage(null);
    setListPage(null);
    setError("");
  }, [resetSeq]);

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
        setError(t("cannotReachSpotify"));
      } else if (err) {
        setError(
          err === "cdp" || err === "no-spicetify"
            ? t("spotifyNotResponding")
            : err === "logged-out"
            ? t("spotifyLoggedOut")
            : err === "search-failed"
            ? t("searchFailed")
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
            name: t("likedTracks"),
            img: "",
            sub: t("trackCount", { n: (res.tracks || []).length }),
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

  const back = useCallback(() => {
    setPage({ kind: "root" });
    // The root list may be shorter than the page we came from: ask for a
    // scroll-to-top on the next frame so the cover is visible again.
    browseUpdate({ topSeq: browseStore.topSeq + 1 });
  }, []);

  const loadingText = loading ? t("loading") : t("nothingToShow");

  return (
    <div ref={rootRef}>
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
              if (id === "search") {
                // Remember where we came from: cancelling an empty search
                // returns there, at the top, instead of leaving an empty
                // "Search" tab behind.
                if (tab !== "search") {
                  browseUpdate({ prevTab: tab });
                }
                setTab("search");
                setPage({ kind: "root" });
                openSearchPrompt(query, doSearch, doSearch, (value) => {
                  if (value.trim()) {
                    return;
                  }
                  setTab(browseStore.prevTab);
                  setPage({ kind: "root" });
                  browseUpdate({ topSeq: browseStore.topSeq + 1 });
                });
                return;
              }
              setTab(id);
              setPage({ kind: "root" });
            }}
          >
            {icon}
            <span>{t(label)}</span>
          </DialogButton>
        ))}
      </Focusable>

      <div
        ref={pageTopRef}
        // Short pages (a single, a 2-track album) must still be tall enough
        // for the page top to reach the top of the scroll panel.
        style={page.kind === "root" ? undefined : { minHeight: "100vh" }}
      >
      {page.kind === "root" && tab === "search" && (
        <>
          {search ? (
            <>
              <Section
                title={t("sectionArtists")}
                items={search.artists}
                onSelect={openItem}
              />
              <Section
                title={t("sectionTracks")}
                items={search.tracks}
                onSelect={openItem}
              />
              <Section
                title={t("sectionAlbums")}
                items={search.albums}
                onSelect={openItem}
              />
              <Section
                title={t("sectionPlaylists")}
                items={search.playlists}
                onSelect={openItem}
              />
              {!loading && !error && !search.tracks?.length &&
                !search.artists?.length && !search.albums?.length &&
                !search.playlists?.length && <Note text={t("noResults")} />}
            </>
          ) : (
            <Note
              text={
                searching || loading
                  ? t("loading")
                  : error
                  ? error
                  : query
                  ? t("noResultsFor", { query })
                  : t("searchHint")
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
                  title={t("sectionMyMusic")}
                  items={[library.liked]}
                  onSelect={openItem}
                />
              )}
              <Section
                title={t("sectionPlaylists")}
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
                title={t("sectionRecent")}
                items={recent}
                onSelect={openItem}
              />
            ) : (
              <Note text={t("noRecent")} />
            )
          ) : (
            <Note text={t("loading")} />
          )}
        </>
      )}

      {page.kind === "artist" && (
        <>
          {artistPage ? (
            <Header
              img={artistPage.img}
              name={artistPage.name}
              sub={artistPage.sub}
            />
          ) : null}
          <PageActions
            uri={`spotify:artist:${page.id}`}
            onBack={back}
            onMore={(anchor) =>
              openPageMenu(
                "artist",
                page.id,
                artistPage?.name || "",
                artistPage?.sub || "",
                artistPage?.img || "",
                anchor
              )
            }
          />
          {artistPage ? (
            <>
              <Section
                title={t("sectionTopTracks")}
                items={artistPage.top}
                onSelect={openItem}
              />
              <Section
                title={t("sectionDiscography")}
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
          {listPage ? (
            <Header img={listPage.img} name={listPage.name} sub={listPage.sub} />
          ) : null}
          <PageActions
            uri={
              page.kind === "liked"
                ? "spotify:collection:tracks"
                : `spotify:${page.kind}:${page.id}`
            }
            onBack={back}
            onMore={
              page.kind === "album"
                ? (anchor) =>
                    openPageMenu(
                      "album",
                      page.id,
                      listPage?.name || "",
                      listPage?.sub || "",
                      listPage?.img || "",
                      anchor
                    )
                : undefined
            }
          />
          {listPage ? (
            <Section
              title={t("sectionTracks")}
              items={listPage.tracks}
              onSelect={openItem}
              context={
                page.kind === "album"
                  ? `spotify:album:${page.id}`
                  : page.kind === "playlist"
                  ? `spotify:playlist:${page.id}`
                  : undefined
              }
            />
          ) : (
            <Note text={loadingText} />
          )}
        </>
      )}

      {error ? <Note text={error} /> : null}

      {page.kind === "root" && (
        <div style={browseFooter}>
          <ToggleField
            label={t("autoUpdate")}
            description={t("autoUpdateDesc")}
            checked={autoUpdate === true}
            disabled={autoUpdate === null}
            onChange={toggleAutoUpdate}
            bottomSeparator="none"
          />
        </div>
      )}
      </div>
    </div>
  );
};
