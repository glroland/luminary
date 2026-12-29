import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AboutDialog from "./components/AboutDialog.jsx";
import LoginDialog from "./components/LoginDialog.jsx";
import LoginScreen from "./components/LoginScreen.jsx";
import { useAuth } from "./auth.jsx";
import ChatWidget from "./components/ChatWidget.jsx";
import Logo from "./components/Logo.jsx";
import AlbumsPage from "./components/AlbumsPage.jsx";
import FacesPage from "./components/FacesPage.jsx";
import FloatingReset from "./components/FloatingReset.jsx";
import ManagementPage from "./components/ManagementPage.jsx";
import PhotoGrid from "./components/PhotoGrid.jsx";
import PhotoModal from "./components/PhotoModal.jsx";
import { UNMATCHED_INDIVIDUAL } from "./unmatched.js";
import Sidebar from "./components/Sidebar.jsx";
import SortControl, { SORT_OPTIONS } from "./components/SortControl.jsx";
import AlbumHeader from "./components/AlbumHeader.jsx";
import TripHeader from "./components/TripHeader.jsx";
import {
  fetchNotedPhotoIds,
  fetchIndividualPhotoIds,
  fetchUnmatchedPhotoIds,
  fetchIndividualGroups,
  fetchIndividuals,
  fetchPhotos,
  fetchJobs,
  addAlbumPhotos,
  addTripPhotos,
  createAlbum,
  deleteAlbum,
  fetchAlbumPhotoIds,
  fetchAlbums,
  removeAlbumPhotos,
  updateAlbum,
  dismissTrip,
  fetchTagPhotoIds,
  fetchTags,
  fetchTripLocations,
  fetchTripPhotoIds,
  fetchTrips,
  mergeTrips,
  removeTripPhotos,
  splitTrip,
  setPhotoRotation,
  updateTrip,
} from "./api/client.js";
import { clearDescriptions } from "./descriptions.js";
import { applyTheme, getStoredTheme } from "./theme.js";
import { getInitialSidebarOpen, storeSidebarOpen } from "./sidebar.js";

import { matchesLocation } from "./locations.js";
import { orderByIds } from "./trips.js";
import { isVideo } from "./media.js";

const POLL_INTERVAL_MS = 1000;
const SHOW_OUTINGS_KEY = "luminary.showDayOutings";

function storedShowOutings() {
  try {
    return window.localStorage.getItem(SHOW_OUTINGS_KEY) === "1";
  } catch {
    return false;
  }
}
// Placeholder tiles shown while the photo list is first loading.
const SKELETON_TILE_COUNT = 24;

// A photo's directory is everything in its (root-relative) filename
// before the last "/" -- "" for one directly under the photos root.
function directoryOf(filename) {
  const slash = filename.lastIndexOf("/");
  return slash === -1 ? "" : filename.slice(0, slash);
}

// A photo's full date key, "YYYY-MM-DD", derived from created_at -- the
// same zero-padded shape Sidebar.jsx's buildDateTree groups photos into
// (year -> month -> day). Null for a missing/unparseable created_at (such
// a photo never matches a date filter, same as how one with no filename
// directory can still match the "" root of the folder tree, but there's
// no equivalent root bucket for dates since every photo either has one or
// doesn't). Because every segment is fixed-width and "-"-separated, a
// plain startsWith against a shorter selectedDate (just the year, or
// year-month) can't accidentally match a different year/month -- the
// separator always lands on a boundary.
function dateKeyOf(createdAt) {
  if (!createdAt) return null;
  const date = new Date(createdAt);
  if (Number.isNaN(date.getTime())) return null;
  const year = String(date.getFullYear());
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

// A photo's date as a number for sorting, or null when it has none (the
// API sends created_at: null for an undated photo -- `new Date(null)`
// would silently be 1970).
function timeOf(photo) {
  if (!photo.created_at) return null;
  const time = new Date(photo.created_at).getTime();
  return Number.isNaN(time) ? null : time;
}

// Undated photos go last in either direction, so they stay one run (the
// grid's "Undated" section) at the end.
function compareDates(a, b, direction) {
  const timeA = timeOf(a);
  const timeB = timeOf(b);
  if (timeA === null || timeB === null) return (timeA === null) - (timeB === null);
  return (timeA - timeB) * direction;
}

// Comparator backing SortControl.jsx's options. Folder sort breaks ties by
// filename (rather than leaving same-folder photos in whatever order they
// arrived in) so the result is still deterministic within a folder.
function comparePhotos(a, b, sortOrder) {
  switch (sortOrder) {
    case "date-asc":
      return compareDates(a, b, 1);
    case "filename-asc":
      return a.filename.localeCompare(b.filename);
    case "filename-desc":
      return b.filename.localeCompare(a.filename);
    case "folder-asc":
      return (
        directoryOf(a.filename).localeCompare(directoryOf(b.filename)) ||
        a.filename.localeCompare(b.filename)
      );
    case "folder-desc":
      return (
        directoryOf(b.filename).localeCompare(directoryOf(a.filename)) ||
        a.filename.localeCompare(b.filename)
      );
    case "date-desc":
    default:
      return compareDates(a, b, -1);
  }
}

export default function App() {
  // Who is using the app. The API enforces the same rules (docs/security.md);
  // here it decides what to show.
  const { loading: authLoading, authenticated, isAdmin, isEditor, canSignIn, authEnabled, signedIn, displayName, logout, canChangePassword, changePassword } = useAuth();
  // Set by the API when the user comes back from changing their password.
  const [passwordResult, setPasswordResult] = useState(() => new URLSearchParams(window.location.search).get("password"));
  useEffect(() => {
    const url = new URL(window.location.href);
    if (!url.searchParams.has("password")) return;
    url.searchParams.delete("password");
    window.history.replaceState(window.history.state, "", url);
  }, []);
  const [loginOpen, setLoginOpen] = useState(false);
  const [photos, setPhotos] = useState([]);
  const [selectedPhoto, setSelectedPhoto] = useState(null);
  // Photos with a note, for the gallery's badge.
  const [notedIds, setNotedIds] = useState(() => new Set());
  const handleHasNotesChange = useCallback((photoId, hasNotes) => {
    setNotedIds((prev) => {
      const next = new Set(prev);
      if (hasNotes) next.add(photoId);
      else next.delete(photoId);
      return next;
    });
  }, []);
  // Boxes the floating chat's object search located in selectedPhoto
  // for its latest turn; PhotoModal draws them. PhotoChat clears them
  // itself whenever the open photo changes.
  const [chatBoxes, setChatBoxes] = useState([]);
  const [error, setError] = useState(null);
  const [isLoading, setIsLoading] = useState(true);
  // The server's one shared snapshot of every background job (see
  // GET /api/jobs) -- null until first fetched.
  const [jobs, setJobs] = useState(null);
  const [requestedView, setView] = useState("gallery"); // "gallery" | "manage" | "faces" | "albums"
  // Only an admin may see the Manage page and only an editor (or admin) the
  // Faces page, whatever was asked for.
  const view =
    requestedView === "manage" && isAdmin
      ? "manage"
      : requestedView === "faces" && isEditor
        ? "faces"
        : requestedView === "albums" && isEditor
          ? "albums"
          : "gallery";
  // The Faces page opens photos with the face boxes already showing, and
  // reloads its lists when the viewer closes (faces may have been tagged).
  const [facesReloadKey, setFacesReloadKey] = useState(0);
  const [sidebarOpen, setSidebarOpen] = useState(getInitialSidebarOpen);
  // null means no filter (all photos); otherwise a directory path as it
  // appears in photo.filename, matched by directoryOf() below including
  // its subdirectories. "" is distinct from null -- it's the sidebar's
  // fixed "(Root)" entry, which narrows to photos with no directory
  // component at all (directoryOf() === ""), since those have no segment
  // of their own to select from the folder tree otherwise. Mutually
  // exclusive with selectedIndividual/searchResults below -- the
  // sidebar's parent sections (see Sidebar.jsx) are alternative ways to
  // narrow the same grid, not combinable filters.
  const [selectedDirectory, setSelectedDirectory] = useState(null);
  // null means no date filter; otherwise a dateKeyOf()-shaped string at
  // whichever granularity was clicked in the sidebar's "By Date" tree --
  // "2024" (year), "2024-05" (year-month), or "2024-05-14" (a single day).
  // Mutually exclusive with the other filters above, same convention.
  const [selectedDate, setSelectedDate] = useState(null);
  // null means no location filter; otherwise a locations.js path key (or
  // LOCATION_UNKNOWN) chosen in the sidebar's "By Location" tree.
  const [selectedLocation, setSelectedLocation] = useState(null);
  // null means no media-type filter; otherwise "photo" (everything that isn't
  // a movie, animated images included) or "video". Mutually exclusive with
  // the other filters, same convention.
  const [selectedType, setSelectedType] = useState(null);
  // The catalogued-individuals list for the sidebar's "Individuals"
  // section; ManagementPage owns the full CRUD lifecycle for these, this
  // is just a read-only copy kept here so Sidebar can render it without
  // every page needing its own fetch.
  const [individuals, setIndividuals] = useState([]);
  const [individualGroups, setIndividualGroups] = useState([]);
  // null means no individual filter; otherwise a person id, matched against
  // individualPhotoIds below (that person's tagged photos, fetched
  // whenever the selection changes).
  const [selectedIndividual, setSelectedIndividual] = useState(null);
  const [individualPhotoIds, setIndividualPhotoIds] = useState(null);
  // The sidebar's "By Tag" section: the tag list (with photo counts), the
  // selected tag id (null = no tag filter), and that tag's photo ids --
  // same shape as selectedIndividual/individualPhotoIds above. tagsVersion
  // is bumped by every loadTags() so the selected tag's ids are re-fetched
  // too (a photo may have been tagged/untagged in the modal or the
  // management page since they were last fetched).
  const [tags, setTags] = useState([]);
  const [selectedTag, setSelectedTag] = useState(null);
  const [tagPhotoIds, setTagPhotoIds] = useState(null);
  const [tagsVersion, setTagsVersion] = useState(0);
  // The sidebar's "By Album" section (albums.py). An album's contents are
  // computed by the server whenever its ids are fetched, so albumsVersion
  // (bumped by every loadAlbums()) re-fetches the selected album after
  // anything that could change them: an edit, a tag, a tagged face.
  const [albums, setAlbums] = useState([]);
  const [selectedAlbum, setSelectedAlbum] = useState(null);
  const [albumPhotoIds, setAlbumPhotoIds] = useState(null);
  const [albumsVersion, setAlbumsVersion] = useState(0);
  const defaultAlbumAppliedRef = useRef(false);
  // The sidebar's "By Trip" section: detected trips (trips.py), the
  // selected trip id (null = no trip filter), its photo ids in the trip's own
  // chronological order, and what its map draws. `selectedStop` is the map
  // stop (an index into tripLocations.stops) the gallery is narrowed to, or
  // null for the whole trip. tripsVersion is bumped by every loadTrips() so
  // the selected trip is re-fetched after a rebuild. Day outings are hidden
  // unless the sidebar's toggle (remembered in localStorage) is on.
  const [trips, setTrips] = useState([]);
  const [selectedTrip, setSelectedTrip] = useState(null);
  const [tripPhotoIds, setTripPhotoIds] = useState(null);
  const [tripLocations, setTripLocations] = useState(null);
  const [selectedStop, setSelectedStop] = useState(null);
  const [tripsVersion, setTripsVersion] = useState(0);
  const [showOutings, setShowOutings] = useState(storedShowOutings);
  // Search is done by asking the chat (ChatWidget.jsx): the model runs a
  // search tool server-side and the reply carries its search list -- the
  // matching photo ids, each with a match score (handleSearchResults
  // below). searchResults is what narrows the grid --
  // null means the search filter isn't selected (same "null = no filter"
  // convention as selectedDirectory/selectedIndividual above), an array
  // (possibly empty, meaning "no matches") means it is. Kept in the API's
  // own best-score-first order -- never re-sorted here. lastSearchResults
  // remembers the most recent search (null before the first one) so the
  // sidebar's "Search Results" row can bring it back after browsing away.
  const [searchResults, setSearchResults] = useState(null);
  const [lastSearchResults, setLastSearchResults] = useState(null);
  const searchSeqRef = useRef(0);
  const searchResultsShownRef = useRef(false);
  searchResultsShownRef.current = searchResults !== null;
  // Bumped by resetGrid() whenever the filter/sort/search changes, and
  // used as PhotoGrid's `key` -- remounting it is what sends its
  // infinite-scroll window (see PhotoGrid.jsx) back to the first batch.
  // Deliberately *not* bumped when the photo list is merely reloaded
  // (after a sync), so that doesn't throw away how far someone has
  // scrolled.
  const [gridGeneration, setGridGeneration] = useState(0);
  // Viewport position of the tile that was clicked to open selectedPhoto,
  // which PhotoModal's open animation scales up from; null when the photo
  // was opened some other way (ManagementPage's "go to photo").
  const [modalOrigin, setModalOrigin] = useState(null);
  const [theme, setTheme] = useState(getStoredTheme);
  const [aboutOpen, setAboutOpen] = useState(false);
  // Gallery sort order (date/filename/folder, see SortControl.jsx). Not
  // applied while a search is active -- see visiblePhotos below.
  const [sortOrder, setSortOrder] = useState(SORT_OPTIONS[0].value);
  const headerRef = useRef(null);

  useEffect(() => {
    applyTheme(theme);
  }, [theme]);

  // A new filter/sort is a new list: start it from the top, both the
  // rendered window and the scroll position (otherwise the page stays
  // scrolled deep into a list that now only has its first batch rendered).
  function resetGrid() {
    setGridGeneration((prev) => prev + 1);
    if (window.scrollY > 0) window.scrollTo(0, 0);
  }

  function handleSelectPhoto(photo, origin) {
    setModalOrigin(origin ?? null);
    setSelectedPhoto(photo);
  }

  // Turn a photo (45-degree steps, see rotation.js). The API rotates the
  // images it serves; here every copy of the photo the page holds -- the
  // list, the open photo, the search results (which are copies) -- takes the
  // new angle, which also changes the thumbnail/original URLs and so reloads
  // them. A rejection is the caller's to show.
  async function handleRotatePhoto(photo, rotation) {
    const updated = await setPhotoRotation(photo.id, rotation);
    const turn = (candidate) =>
      candidate.id === updated.id ? { ...candidate, rotation: updated.rotation } : candidate;
    setPhotos((prev) => prev.map(turn));
    setSelectedPhoto((prev) => (prev ? turn(prev) : prev));
    setSearchResults((prev) => (prev ? prev.map(turn) : prev));
    setLastSearchResults((prev) => (prev ? prev.map(turn) : prev));
  }

  const loadPhotos = useCallback(async () => {
    setIsLoading(true);
    try {
      const data = await fetchPhotos();
      clearDescriptions();
      setPhotos(data);
      setError(null);
    } catch (err) {
      setError(err.message);
    } finally {
      setIsLoading(false);
    }
  }, []);

  const loadIndividuals = useCallback(() => {
    fetchIndividuals()
      .then(setIndividuals)
      .catch((err) => setError(err.message));
    fetchIndividualGroups()
      .then(setIndividualGroups)
      .catch((err) => setError(err.message));
  }, []);

  // However the Manage page is left (Back, header button, sidebar), its edits
  // to individuals must reach the sidebar and the Faces page.
  const previousViewRef = useRef(view);
  useEffect(() => {
    if (previousViewRef.current === "manage" && view !== "manage") loadIndividuals();
    previousViewRef.current = view;
  }, [view, loadIndividuals]);

  const loadAlbums = useCallback(() => {
    fetchAlbums()
      .then((list) => {
        setAlbums(list);
        // A selected album deleted since can't filter anything any more.
        setSelectedAlbum((prev) => (prev !== null && !list.some((album) => album.id === prev) ? null : prev));
        // The default album (if any) opens the gallery -- once, on the page's
        // first album load, and only if nothing was picked in the meantime.
        if (!defaultAlbumAppliedRef.current) {
          defaultAlbumAppliedRef.current = true;
          const defaultAlbum = list.find((album) => album.is_default);
          if (defaultAlbum) setSelectedAlbum((prev) => prev ?? defaultAlbum.id);
        }
        setAlbumsVersion((prev) => prev + 1);
      })
      .catch((err) => setError(err.message));
  }, []);

  const loadTags = useCallback(() => {
    fetchTags()
      .then((list) => {
        setTags(list);
        // A selected tag deleted since (on the management page) can't
        // filter anything any more -- drop the filter rather than 404.
        setSelectedTag((prev) => (prev !== null && !list.some((tag) => tag.id === prev) ? null : prev));
        setTagsVersion((prev) => prev + 1);
      })
      .catch((err) => setError(err.message));
    // An album's contents follow its tags (and tagged faces).
    loadAlbums();
  }, [loadAlbums]);

  const loadTrips = useCallback(() => {
    fetchTrips()
      .then((list) => {
        setTrips(list);
        // A selected trip that no longer exists (a rebuild dropped it) can't
        // filter anything any more -- drop the filter rather than 404.
        setSelectedTrip((prev) => (prev !== null && !list.some((trip) => trip.id === prev) ? null : prev));
        setTripsVersion((prev) => prev + 1);
      })
      .catch((err) => setError(err.message));
  }, []);

  const refreshJobs = useCallback(
    (known) => {
      // Job status is admin-only (the API refuses it to guests).
      if (!isAdmin) return Promise.resolve();
      if (known) {
        setJobs(known);
        return Promise.resolve();
      }
      return fetchJobs()
        .then(setJobs)
        .catch(() => {});
    },
    [isAdmin]
  );

  // Nothing is fetched until the API has said who this is (and let them in).
  useEffect(() => {
    if (!authenticated) return;
    loadPhotos();
    loadIndividuals();
    loadTags();
    loadTrips();
    refreshJobs();
    // Only drives a badge, so a failure is ignored.
    fetchNotedPhotoIds()
      .then((ids) => setNotedIds(new Set(ids)))
      .catch(() => {});
  }, [authenticated, loadPhotos, loadIndividuals, loadTags, loadTrips, refreshJobs]);

  // Keep the job snapshot fresh while it can matter: any job running (it
  // may be someone else's, and ending one reloads the gallery), or the
  // Manage page open (where anyone can start or watch one).
  const jobActive = Boolean(jobs?.active);
  useEffect(() => {
    if (!jobActive && view !== "manage") return undefined;
    const timer = setInterval(refreshJobs, POLL_INTERVAL_MS);
    return () => clearInterval(timer);
  }, [jobActive, view, refreshJobs]);

  // Fetches the selected individual's tagged photo ids whenever the
  // selection changes -- the faces endpoint, not a bulk photos-by-person
  // one, since that's what the API already exposes (ManagementPage's
  // accordions use the same call for the same reason).
  useEffect(() => {
    if (selectedIndividual === null) {
      setIndividualPhotoIds(null);
      return;
    }
    let cancelled = false;
    const ids =
      selectedIndividual === UNMATCHED_INDIVIDUAL
        ? fetchUnmatchedPhotoIds()
        : fetchIndividualPhotoIds(selectedIndividual);
    ids
      .then((list) => {
        if (!cancelled) setIndividualPhotoIds(new Set(list));
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedIndividual]);

  // Same as the individual effect above, for the selected tag.
  useEffect(() => {
    if (selectedTag === null) {
      setTagPhotoIds(null);
      return;
    }
    let cancelled = false;
    fetchTagPhotoIds(selectedTag)
      .then((ids) => {
        if (!cancelled) setTagPhotoIds(new Set(ids));
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedTag, tagsVersion]);

  // Same as the tag effect above, for the selected album. The server
  // computes the ids on every request, so they are always current.
  useEffect(() => {
    if (selectedAlbum === null) {
      setAlbumPhotoIds(null);
      return;
    }
    let cancelled = false;
    fetchAlbumPhotoIds(selectedAlbum)
      .then((ids) => {
        if (!cancelled) setAlbumPhotoIds(ids);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedAlbum, albumsVersion]);

  // Album edits reject on failure so the header's form / the grid's menu
  // can show why. Each reloads the album list (counts) and, through
  // albumsVersion, the selected album's photos.
  async function handleCreateAlbumWith(name, photoIds) {
    const album = await createAlbum({ name });
    if (photoIds.length > 0) await addAlbumPhotos(album.id, photoIds);
    loadAlbums();
  }

  // The Albums page's "Create album": an empty album, filled from the gallery.
  async function handleCreateEmptyAlbum(name) {
    await createAlbum({ name });
    loadAlbums();
  }

  async function handleAddToAlbum(albumId, photoIds) {
    await addAlbumPhotos(albumId, photoIds);
    loadAlbums();
  }

  // Removal lives on the Albums page, not in the gallery's menu.
  async function handleRemoveFromAlbumById(albumId, photoIds) {
    await removeAlbumPhotos(albumId, photoIds);
    loadAlbums();
  }

  // The Albums page's slideshow interval (and any other single-field change).
  async function handleUpdateAlbumById(albumId, patch) {
    await updateAlbum(albumId, patch);
    loadAlbums();
  }

  async function handleSaveAlbum(patch) {
    await updateAlbum(selectedAlbum, patch);
    loadAlbums();
    resetGrid();
  }

  async function handleDeleteAlbum() {
    await deleteAlbum(selectedAlbum);
    setSelectedAlbum(null);
    loadAlbums();
    resetGrid();
  }

  // Same as the tag effect above, for the selected trip -- its ids arrive in
  // the trip's own order -- plus the map's stops. Changing trips drops any
  // stop selection.
  useEffect(() => {
    setSelectedStop(null);
    if (selectedTrip === null) {
      setTripPhotoIds(null);
      setTripLocations(null);
      return undefined;
    }
    let cancelled = false;
    fetchTripPhotoIds(selectedTrip)
      .then((ids) => {
        if (!cancelled) setTripPhotoIds(ids);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      });
    fetchTripLocations(selectedTrip)
      .then((locations) => {
        if (!cancelled) setTripLocations(locations);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedTrip, tripsVersion]);

  // Trip edits. Each one reloads the trip list, which also re-fetches the
  // selected trip's photos and map. They reject on failure so the control
  // that asked (the header's panel, the grid's menu) can show why.
  async function handleRenameTrip(name) {
    await updateTrip(selectedTrip, { name });
    loadTrips();
  }

  async function handleMergeTrip(otherId) {
    const survivor = await mergeTrips([selectedTrip, otherId]);
    setSelectedTrip(survivor.id);
    loadTrips();
    resetGrid();
  }

  async function handleSplitTrip(at) {
    await splitTrip(selectedTrip, at);
    loadTrips();
    resetGrid();
  }

  async function handleDismissTrip() {
    await dismissTrip(selectedTrip);
    setSelectedTrip(null);
    setSelectedAlbum(null);
    setSelectedType(null);
    loadTrips();
    resetGrid();
  }

  async function handleAddToTrip(tripId, photoIds) {
    await addTripPhotos(tripId, photoIds);
    loadTrips();
  }

  async function handleRemoveFromTrip(photoIds) {
    await removeTripPhotos(selectedTrip, photoIds);
    loadTrips();
  }

  async function handleSetTripCover(photoId) {
    await updateTrip(selectedTrip, { cover_photo_id: photoId });
    loadTrips();
  }

  function handleToggleOutings(value) {
    setShowOutings(value);
    try {
      window.localStorage.setItem(SHOW_OUTINGS_KEY, value ? "1" : "0");
    } catch {
      // Not remembered; the toggle still works for this visit.
    }
  }

  // Used by ManagementPage's per-face "go to the photo this was tagged
  // from" -- looks the photo up in the already-loaded list rather than
  // fetching it again, since the full list is already in memory here.
  function handleNavigateToPhoto(photoId) {
    const photo = photos.find((candidate) => candidate.id === photoId);
    if (!photo) return;
    setView("gallery");
    handleSelectPhoto(photo);
  }

  // A link in a chat reply: show everything in that trip/tag/individual/
  // album, exactly as picking it in the sidebar does (every other filter
  // cleared, any open photo closed).
  function handleChatNavigate(kind, id) {
    setSelectedDirectory(null);
    setSelectedDate(null);
    setSelectedLocation(null);
    setSelectedType(null);
    setSearchResults(null);
    setSelectedPhoto(null);
    setSelectedIndividual(kind === "individual" ? id : null);
    setSelectedTag(kind === "tag" ? id : null);
    setSelectedAlbum(kind === "album" ? id : null);
    setSelectedTrip(kind === "trip" ? id : null);
    setView("gallery");
    resetGrid();
  }

  // Shows `results` as the gallery's "Search Results": every other filter
  // is cleared (same "selecting one filter clears the others" rule the
  // sidebar sections follow) and any open photo is closed, since the
  // results are what the user asked to see.
  function showSearchResults(results) {
    setSearchResults(results);
    setSelectedDirectory(null);
    setSelectedIndividual(null);
    setSelectedTag(null);
    setSelectedTrip(null);
    setSelectedAlbum(null);
    setSelectedType(null);
    setSelectedDate(null);
    setSelectedLocation(null);
    setSelectedPhoto(null);
    setView("gallery");
    resetGrid();
  }

  // The chat changed its search list: `entries` are {id, filename, score}
  // (score 0-1), best score first. They're looked up in the already-loaded
  // list, like handleNavigateToPhoto above; an id not in it (indexed since
  // the list was loaded) is skipped. Each result is a copy of the photo
  // carrying its `search_score`, which PhotoCard shows on the tile.
  //
  // If any id is missing the loaded list is stale (photos re-indexed with new
  // ids, a sync from another tab, ...): reload it once and look again, rather
  // than silently showing fewer photos than the chat just announced.
  async function handleSearchResults(entries, { update = false } = {}) {
    // Replies can overlap a slow photo-list reload; only the newest applies.
    const seq = ++searchSeqRef.current;
    let loaded = photos;
    if (entries.some((entry) => !loaded.some((photo) => photo.id === entry.id))) {
      try {
        loaded = await fetchPhotos();
        setPhotos(loaded);
      } catch {
        // Keep what we have; the lookup below skips what it can't find.
      }
    }
    const byId = new Map(loaded.map((photo) => [photo.id, photo]));
    const results = entries
      .filter((entry) => byId.has(entry.id))
      .map((entry) => ({ ...byId.get(entry.id), search_score: entry.score }));
    if (results.length < entries.length) {
      console.warn(
        `Search returned ${entries.length} photos but only ${results.length} are in the photo list`,
      );
    }
    if (seq !== searchSeqRef.current) return;
    setLastSearchResults(results);
    // A later event of the same turn (the model narrowed or extended the
    // list): swap the list in place, keeping scroll position, the open
    // photo and the grid's window. Only if the results are still showing --
    // someone who clicked away mid-turn isn't pulled back.
    if (!update) showSearchResults(results);
    else if (searchResultsShownRef.current) setSearchResults(results);
  }

  // The same list in the shape the chat API takes it back in: sent with
  // every chat message so the model's tools can filter or truncate the
  // last search (the list itself never goes through the model's context).
  const chatSearchList = useMemo(
    () =>
      lastSearchResults === null
        ? null
        : lastSearchResults.map((photo) => ({
            id: photo.id,
            filename: photo.filename,
            score: photo.search_score,
          })),
    [lastSearchResults]
  );

  // Memoised so the array keeps its identity across unrelated re-renders
  // (sync-status polling, the modal opening) -- PhotoGrid's own memoised
  // section grouping depends on that. Search results keep the order the
  // search returned them in -- never re-sorted here (see SortControl.jsx's
  // comment).
  const visiblePhotos = useMemo(() => {
    if (searchResults !== null) return searchResults;
    if (selectedAlbum !== null) {
      // An album arrives in the server's order (newest first) -- or, with
      // no date to go on, as computed; the sort control reorders it.
      const wanted = new Set(albumPhotoIds ?? []);
      return photos.filter((photo) => wanted.has(photo.id)).sort((a, b) => comparePhotos(a, b, sortOrder));
    }
    if (selectedTrip !== null) {
      // A trip keeps its own chronological order -- never the sort control's.
      const inTrip = orderByIds(photos, tripPhotoIds ?? []);
      const stopIds = selectedStop !== null ? tripLocations?.stops[selectedStop]?.photo_ids : null;
      if (!stopIds) return inTrip;
      const wanted = new Set(stopIds);
      return inTrip.filter((photo) => wanted.has(photo.id));
    }
    const filtered =
      selectedIndividual !== null
        ? photos.filter((photo) => individualPhotoIds?.has(photo.id))
        : selectedTag !== null
          ? photos.filter((photo) => tagPhotoIds?.has(photo.id))
          : selectedDirectory !== null
          ? photos.filter((photo) => {
              const dir = directoryOf(photo.filename);
              return dir === selectedDirectory || dir.startsWith(`${selectedDirectory}/`);
            })
          : selectedType !== null
            ? photos.filter((photo) => (selectedType === "video") === isVideo(photo))
          : selectedLocation !== null
            ? photos.filter((photo) => matchesLocation(photo, selectedLocation))
          : selectedDate !== null
            ? photos.filter((photo) => {
                const key = dateKeyOf(photo.created_at);
                return key !== null && (key === selectedDate || key.startsWith(`${selectedDate}-`));
              })
            : [...photos];
    return filtered.sort((a, b) => comparePhotos(a, b, sortOrder));
  }, [
    photos,
    searchResults,
    selectedIndividual,
    individualPhotoIds,
    selectedTag,
    tagPhotoIds,
    selectedAlbum,
    albumPhotoIds,
    selectedTrip,
    tripPhotoIds,
    tripLocations,
    selectedStop,
    selectedDirectory,
    selectedLocation,
    selectedType,
    selectedDate,
    sortOrder,
  ]);

  // Section headers in the grid follow the sort: by month for the date
  // sorts, by folder for the folder sorts, none for filename sorts or
  // search results (relevance order) -- see PhotoGrid.jsx's `groupBy`.
  const groupBy =
    searchResults !== null
      ? null
      : selectedTrip !== null
        ? "day"
        : sortOrder.startsWith("date")
        ? "month"
        : sortOrder.startsWith("folder")
          ? "folder"
          : null;

  // Shared by the header's hamburger and the copy PhotoGrid shows in its
  // stuck section header. Stable identity: it's a PhotoGrid effect dep.
  // Saved only here, so the screen-size default is never recorded as a choice.
  const handleToggleSidebar = useCallback(() => {
    setSidebarOpen(!sidebarOpen);
    storeSidebarOpen(!sidebarOpen);
  }, [sidebarOpen]);

  // Wait for the session check, then (if sign-in is required) the login screen.
  if (authLoading) return null;
  if (!authenticated) return <LoginScreen />;

  return (
    <div className="app">
      {/* A traditional sidebar: it's a column in this flex layout, not a
          fixed overlay, so leaving it open never blocks the main view
          beside it (see Sidebar.jsx/styles.css's ".sidebar" rules). It's
          the first child here, flush against the window's left edge with
          no gap, regardless of open/closed state. */}
      <Sidebar
        open={sidebarOpen}
        photos={photos}
        selectedDirectory={selectedDirectory}
        onSelectDirectory={(directory) => {
          setSelectedDirectory(directory);
          setSelectedIndividual(null);
          setSelectedTag(null);
          setSelectedDate(null);
          setSelectedLocation(null);
          setSelectedTrip(null);
          setSelectedAlbum(null);
          setSelectedType(null);
          setSearchResults(null);
          setView("gallery");
          resetGrid();
        }}
        individuals={individuals}
        individualGroups={individualGroups}
        selectedIndividual={selectedIndividual}
        onSelectIndividual={(personId) => {
          setSelectedIndividual(personId);
          setSelectedTag(null);
          setSelectedDirectory(null);
          setSelectedDate(null);
          setSelectedLocation(null);
          setSelectedTrip(null);
          setSelectedAlbum(null);
          setSelectedType(null);
          setSearchResults(null);
          setView("gallery");
          resetGrid();
        }}
        albums={albums}
        selectedAlbum={selectedAlbum}
        onSelectAlbum={(albumId) => {
          setSelectedAlbum(albumId);
          setSelectedTag(null);
          setSelectedDirectory(null);
          setSelectedIndividual(null);
          setSelectedDate(null);
          setSelectedLocation(null);
          setSelectedTrip(null);
          setSelectedType(null);
          setSearchResults(null);
          setView("gallery");
          resetGrid();
        }}
        tags={tags}
        selectedTag={selectedTag}
        onSelectTag={(tagId) => {
          setSelectedTag(tagId);
          setSelectedDirectory(null);
          setSelectedIndividual(null);
          setSelectedDate(null);
          setSelectedLocation(null);
          setSelectedTrip(null);
          setSelectedAlbum(null);
          setSelectedType(null);
          setSearchResults(null);
          setView("gallery");
          resetGrid();
        }}
        selectedLocation={selectedLocation}
        onSelectLocation={(locationKey) => {
          setSelectedLocation(locationKey);
          setSelectedDirectory(null);
          setSelectedIndividual(null);
          setSelectedTag(null);
          setSelectedDate(null);
          setSelectedTrip(null);
          setSelectedAlbum(null);
          setSelectedType(null);
          setSearchResults(null);
          setView("gallery");
          resetGrid();
        }}
        selectedType={selectedType}
        onSelectType={(type) => {
          setSelectedType(type);
          setSelectedDirectory(null);
          setSelectedIndividual(null);
          setSelectedTag(null);
          setSelectedDate(null);
          setSelectedLocation(null);
          setSelectedTrip(null);
          setSelectedAlbum(null);
          setSearchResults(null);
          setView("gallery");
          resetGrid();
        }}
        trips={trips}
        selectedTrip={selectedTrip}
        showOutings={showOutings}
        onToggleOutings={handleToggleOutings}
        onSelectTrip={(tripId) => {
          setSelectedTrip(tripId);
          setSelectedAlbum(null);
          setSelectedType(null);
          setSelectedDirectory(null);
          setSelectedIndividual(null);
          setSelectedTag(null);
          setSelectedDate(null);
          setSelectedLocation(null);
          setSearchResults(null);
          setView("gallery");
          resetGrid();
        }}
        selectedDate={selectedDate}
        onSelectDate={(dateKey) => {
          setSelectedDate(dateKey);
          setSelectedLocation(null);
          setSelectedDirectory(null);
          setSelectedIndividual(null);
          setSelectedTag(null);
          setSelectedTrip(null);
          setSelectedAlbum(null);
          setSelectedType(null);
          setSearchResults(null);
          setView("gallery");
          resetGrid();
        }}
        onAllImages={() => {
          setSelectedDirectory(null);
          setSelectedIndividual(null);
          setSelectedTag(null);
          setSelectedDate(null);
          setSelectedLocation(null);
          setSelectedTrip(null);
          setSelectedAlbum(null);
          setSelectedType(null);
          setSearchResults(null);
          setView("gallery");
          resetGrid();
        }}
        onClearSearch={() => {
          // Forget the search entirely; if its results are showing, go
          // back to the full gallery.
          const wasShowing = searchResults !== null;
          setLastSearchResults(null);
          setSearchResults(null);
          if (wasShowing) resetGrid();
        }}
        searchResultCount={lastSearchResults === null ? null : lastSearchResults.length}
        searchActive={searchResults !== null}
        onSearchResults={() => showSearchResults(lastSearchResults ?? [])}
      />
      <div className="app-main">
        <header className="app-header" ref={headerRef}>
          <button
            type="button"
            className="sidebar-toggle"
            onClick={handleToggleSidebar}
            aria-label="Toggle sidebar"
            aria-expanded={sidebarOpen}
          >
            <span className="sidebar-toggle-icon" aria-hidden="true">
              <span />
              <span />
              <span />
            </span>
          </button>
          <Logo animate={!isLoading} />
          {/* Right-aligned header controls (margin-left: auto pushes this
              group against the header's right edge, after the logo). The
              photo count and sort only apply to the gallery view once
              photos are loaded; the theme toggle is always there. */}
          <div className="app-header-controls">
            {view === "gallery" && !isLoading && (
              <>
                {searchResults !== null && (
                  <button
                    type="button"
                    className="reset-search-button"
                    onClick={() => {
                      setSearchResults(null);
                      resetGrid();
                    }}
                  >
                    Reset
                  </button>
                )}
                {visiblePhotos.length > 0 && (
                  <span className="photo-count">
                    {visiblePhotos.length.toLocaleString()} {visiblePhotos.length === 1 ? "photo" : "photos"}
                  </span>
                )}
                {searchResults === null && selectedTrip === null && (
                  <SortControl
                    value={sortOrder}
                    onChange={(value) => {
                      setSortOrder(value);
                      resetGrid();
                    }}
                  />
                )}
              </>
            )}
            <button
              type="button"
              className="theme-toggle about-button"
              onClick={() => setAboutOpen(true)}
              aria-label="About Luminary"
              title="About Luminary"
            >
              <span aria-hidden="true">i</span>
            </button>
            <button
              type="button"
              className="theme-toggle"
              onClick={() => setTheme((prev) => (prev === "dark" ? "light" : "dark"))}
              aria-label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
              title={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
            >
              <span aria-hidden="true">{theme === "dark" ? "\u2600" : "\u263E"}</span>
            </button>
            {isEditor && (
              <button
                type="button"
                className="theme-toggle faces-button"
                onClick={() => setView((prev) => (prev === "faces" ? "gallery" : "faces"))}
                aria-label="Faces"
                title="Correct face tagging"
                aria-pressed={view === "faces"}
              >
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                  <circle cx="12" cy="8" r="4" />
                  <path d="M4 21c0-4 3.6-7 8-7s8 3 8 7" />
                </svg>
              </button>
            )}
            {isEditor && (
              <button
                type="button"
                className="theme-toggle albums-button"
                onClick={() => setView((prev) => (prev === "albums" ? "gallery" : "albums"))}
                aria-label="Albums"
                title="Manage albums"
                aria-pressed={view === "albums"}
              >
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                  <path d="M4 5h13a2 2 0 0 1 2 2v12H6a2 2 0 0 1-2-2zM8 5v14M11 9h5" />
                </svg>
              </button>
            )}
            {isAdmin && (
              <button
                type="button"
                className="theme-toggle manage-button"
                onClick={() => setView((prev) => (prev === "manage" ? "gallery" : "manage"))}
                aria-label="Manage"
                title="Manage"
                aria-pressed={view === "manage"}
              >
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z" />
                </svg>
              </button>
            )}
            {canSignIn && (
              <button type="button" className="signin-button" onClick={() => setLoginOpen(true)}>
                Sign in
              </button>
            )}
            {authEnabled && signedIn && displayName && (
              <span className="signin-user" title={displayName}>
                {displayName}
              </span>
            )}
            {canChangePassword && (
              <button
                type="button"
                className="theme-toggle password-button"
                onClick={() => changePassword()}
                aria-label="Change password"
                title="Change password"
              >
                <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
                  <circle cx="8" cy="15" r="4" />
                  <path strokeLinecap="round" strokeLinejoin="round" d="M11 12l9-9M16 7l3 3M14 9l2 2" />
                </svg>
              </button>
            )}
            {authEnabled && (isEditor || signedIn) && (
              <button type="button" className="signin-button" onClick={() => logout()}>
                Sign out
              </button>
            )}
          </div>
        </header>
        <FloatingReset headerRef={headerRef} />
        {aboutOpen && <AboutDialog onClose={() => setAboutOpen(false)} />}
        {loginOpen && <LoginDialog onClose={() => setLoginOpen(false)} />}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        {(passwordResult === "updated" || passwordResult === "failed") && (
          <p className={passwordResult === "failed" ? "error" : "notice"} role="status">
            {passwordResult === "updated" ? "Your password was changed." : "Your password could not be changed."}{" "}
            <button type="button" className="signin-button" onClick={() => setPasswordResult(null)}>
              Dismiss
            </button>
          </p>
        )}
        {view === "albums" ? (
          <AlbumsPage
            albums={albums}
            photos={photos}
            tags={tags}
            individuals={individuals}
            onBack={() => setView("gallery")}
            onCreateAlbum={handleCreateEmptyAlbum}
            onRemovePhotos={handleRemoveFromAlbumById}
            onUpdateAlbum={handleUpdateAlbumById}
            onOpenPhoto={(photo) => handleSelectPhoto(photo)}
            onOpenAlbum={(albumId) => {
              setSelectedAlbum(albumId);
              setSelectedTag(null);
              setSelectedDirectory(null);
              setSelectedIndividual(null);
              setSelectedDate(null);
              setSelectedLocation(null);
              setSelectedTrip(null);
              setSelectedType(null);
              setSearchResults(null);
              setView("gallery");
              resetGrid();
            }}
          />
        ) : view === "faces" ? (
          <FacesPage
            individuals={individuals}
            photos={photos}
            reloadKey={facesReloadKey}
            onBack={() => {
              setView("gallery");
              loadIndividuals();
              loadAlbums();
            }}
            onOpenPhoto={(photo) => handleSelectPhoto(photo)}
          />
        ) : view === "manage" ? (
          <ManagementPage
            jobs={jobs}
            onJobsChange={refreshJobs}
            onBack={() => {
              setView("gallery");
              loadTags();
              loadTrips();
            }}
            onNavigateToPhoto={handleNavigateToPhoto}
            onTripsChanged={loadTrips}
            onPurged={() => {
              setSelectedDirectory(null);
              setSelectedIndividual(null);
              setSelectedTag(null);
              setSelectedDate(null);
              setSelectedLocation(null);
              setSelectedTrip(null);
              setSelectedAlbum(null);
              setSelectedType(null);
              setSearchResults(null);
              setLastSearchResults(null);
              setIndividuals([]);
              setIndividualGroups([]);
              setTags([]);
              setTrips([]);
              setSelectedPhoto(null);
              resetGrid();
              loadPhotos();
            }}
          />
        ) : isLoading ? (
          <div className="photo-grid" aria-label="Loading photos" aria-busy="true">
            {Array.from({ length: SKELETON_TILE_COUNT }, (_, index) => (
              <div key={index} className="photo-skeleton" />
            ))}
          </div>
        ) : (
          <>
            {selectedAlbum !== null && searchResults === null && albums.some((album) => album.id === selectedAlbum) && (
              <AlbumHeader
                key={selectedAlbum}
                album={albums.find((album) => album.id === selectedAlbum)}
                albums={albums}
                tags={tags}
                individuals={individuals}
                onSave={isEditor ? handleSaveAlbum : undefined}
                onDelete={isEditor ? handleDeleteAlbum : undefined}
              />
            )}
            {selectedTrip !== null && searchResults === null && trips.some((trip) => trip.id === selectedTrip) && (
              <TripHeader
                trip={trips.find((trip) => trip.id === selectedTrip)}
                otherTrips={trips.filter((trip) => trip.id !== selectedTrip)}
                onRename={isAdmin ? handleRenameTrip : undefined}
                onMerge={isAdmin ? handleMergeTrip : undefined}
                onSplit={isAdmin ? handleSplitTrip : undefined}
                onDismiss={isAdmin ? handleDismissTrip : undefined}
                locations={tripLocations}
                selectedStop={selectedStop}
                onSelectStop={(index) => {
                  setSelectedStop(index);
                  resetGrid();
                }}
              />
            )}
          <PhotoGrid
            key={gridGeneration}
            photos={visiblePhotos}
            groupBy={groupBy}
            onToggleSidebar={handleToggleSidebar}
            sidebarOpen={sidebarOpen}
            keysEnabled={!selectedPhoto}
            notedIds={notedIds}
            onSelect={handleSelectPhoto}
            trips={trips}
            currentTripId={selectedTrip}
            onAddToTrip={isAdmin ? handleAddToTrip : null}
            onRemoveFromTrip={isAdmin ? handleRemoveFromTrip : null}
            onSetTripCover={isAdmin ? handleSetTripCover : null}
            albums={albums}
            currentAlbumId={selectedAlbum}
            onAddToAlbum={isEditor ? handleAddToAlbum : null}
            onCreateAlbumWith={isEditor ? handleCreateAlbumWith : null}
            emptyMessage={
              searchResults === null
                ? "No photos yet."
                : lastSearchResults === null
                  ? "No search yet. Ask the chat to find photos."
                  : "No photos match your search."
            }
          />
          </>
        )}
        {/* `photos` here is the list the arrow keys/filmstrip step through:
            whatever the gallery is currently showing, in its order. */}
        <PhotoModal
          photo={selectedPhoto}
          photos={visiblePhotos}
          origin={modalOrigin}
          chatBoxes={chatBoxes}
          facesOnOpen={view === "faces"}
          onNavigate={setSelectedPhoto}
          onHasNotesChange={handleHasNotesChange}
          onRotate={isAdmin ? handleRotatePhoto : null}
          onClose={() => {
            setSelectedPhoto(null);
            // Tags may have been added/removed on this photo in the modal.
            loadTags();
            // So may faces; the Faces page (if showing) re-fetches.
            loadIndividuals();
            setFacesReloadKey((prev) => prev + 1);
            // A tagged face can move a photo in or out of an album.
            loadAlbums();
          }}
        />
      </div>
      {/* The chat sees whatever photo is open in the modal, and is also
          how the library is searched. */}
      <ChatWidget
        photo={selectedPhoto}
        searchList={chatSearchList}
        onBoxesChange={setChatBoxes}
        onSearchResults={handleSearchResults}
        onNavigate={handleChatNavigate}
      />
    </div>
  );
}
