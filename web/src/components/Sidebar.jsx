import { useMemo, useState } from "react";
import { useAuth } from "../auth.jsx";
import { UNMATCHED_INDIVIDUAL } from "../unmatched.js";
import { individualThumbnailUrl } from "../api/client.js";
import { buildIndividualSections } from "../individuals.js";
import TripTree from "./TripTree.jsx";
import DateTree from "./DateTree.jsx";
import DirectoryTree from "./DirectoryTree.jsx";
import LocationTree from "./LocationTree.jsx";
import LocationMapDialog from "./LocationMapDialog.jsx";
import { LOCATION_UNKNOWN, buildLocationTree } from "../locations.js";
import { visibleTrips } from "../trips.js";
import { isVideo } from "../media.js";

// Builds a nested {children: {name: node}} tree of every directory that
// appears in `photos`' filenames (relative paths, e.g.
// "vacation/2019/beach.jpg") -- there's no dedicated directory concept in
// the API, just the photos' own paths, so the tree is derived here rather
// than fetched.
function buildTree(photos) {
  const root = { children: {}, count: 0, direct: 0 };
  for (const photo of photos) {
    const parts = photo.filename.split("/");
    parts.pop(); // the filename itself, not a directory
    let node = root;
    // `count` is every photo at or below a node -- the same set selecting
    // that folder filters the grid to (App.jsx matches subdirectories too).
    // root.direct is the "(Root)" entry's: photos with no folder at all.
    root.count += 1;
    if (parts.length === 0) root.direct += 1;
    for (const part of parts) {
      node.children[part] ??= { children: {}, count: 0 };
      node = node.children[part];
      node.count += 1;
    }
  }
  return root;
}

// Builds a nested {children: {key: node}} tree, year -> month -> day, from
// each photo's created_at -- same "derived from the photos themselves, not
// a dedicated API concept" reasoning as buildTree above. Keys are
// zero-padded strings ("05", not "5") so DateTree.jsx's lexical sort and
// App.jsx's "-"-joined dateKeyOf/startsWith filtering agree with each
// other; photos with no (or unparseable) created_at are left out of the
// tree entirely rather than grouped under some placeholder bucket.
function buildDateTree(photos) {
  const root = { children: {} };
  for (const photo of photos) {
    if (!photo.created_at) continue;
    const date = new Date(photo.created_at);
    if (Number.isNaN(date.getTime())) continue;
    const year = String(date.getFullYear());
    const month = String(date.getMonth() + 1).padStart(2, "0");
    const day = String(date.getDate()).padStart(2, "0");
    const yearNode = (root.children[year] ??= { children: {}, count: 0 });
    const monthNode = (yearNode.children[month] ??= { children: {}, count: 0 });
    const dayNode = (monthNode.children[day] ??= { children: {}, count: 0 });
    yearNode.count += 1;
    monthNode.count += 1;
    dayNode.count += 1;
  }
  return root;
}

// A collapsible parent section ("Folders", "Individuals") -- separate from
// each individual DirectoryTree node's own expand/collapse (also +/−
// style, see DirectoryTree.jsx), this just shows/hides the section's whole
// contents so a long individuals list doesn't dominate the sidebar.
// Small stroke icons for the section headers / "All Images" / "Manage".
// Drawn in currentColor so they follow the theme and each row's own
// hover/active colour; always aria-hidden, so a button's accessible name
// stays just its text.
const ICON_PATHS = {
  grid: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
  folder: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  person: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 20a8 8 0 0 1 16 0",
  tag: "M3 12V4a1 1 0 0 1 1-1h8l9 9-9 9zM7.5 7.5h.01",
  pin: "M12 21s-7-6.2-7-11a7 7 0 0 1 14 0c0 4.8-7 11-7 11zM12 12a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z",
  calendar: "M5 6h14a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1zM4 10h16M8 3v4M16 3v4",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4",
  album: "M4 5h13a2 2 0 0 1 2 2v12H6a2 2 0 0 1-2-2zM8 5v14M11 9h5",
  trip: "M4 8h16v11H4zM9 8V5h6v3M4 13h16",
  film: "M4 5h16v14H4zM8 5v14M16 5v14M4 9h4M4 15h4M16 9h4M16 15h4",
  sliders: "M4 7h10M18 7h2M4 17h2M10 17h10M16 4v6M8 14v6",
};

function Icon({ name }) {
  return (
    <svg
      className="sidebar-icon"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={ICON_PATHS[name]} />
    </svg>
  );
}

function Section({ title, icon, expanded, onToggle, children }) {
  return (
    <div className="sidebar-section">
      <button
        type="button"
        className="sidebar-section-header"
        onClick={onToggle}
        aria-expanded={expanded}
      >
        <Icon name={icon} />
        {title}
        {/* A chevron that styles.css rotates off the button's aria-expanded. */}
        <span className="sidebar-section-toggle" aria-hidden="true">
          ›
        </span>
      </button>
      {expanded && children}
    </div>
  );
}

// A traditional, non-overlaying sidebar: it occupies its own column in the
// page's flex layout (see App.jsx/styles.css's ".app"/".sidebar" rules),
// flush against the window's left edge, rather than floating a
// fixed-position panel over the main content -- so it can be left open
// indefinitely without blocking interaction with the gallery/management
// views beside it. The hamburger toggle that opens/closes it lives in
// App.jsx's header, next to the logo, not here -- it has to stay visible
// and clickable regardless of open/closed state, which it couldn't do as
// part of this collapsing <aside>.
//
// The rows and sections narrow the photo grid, mutually exclusive with
// each other (selecting one clears any other filter -- see App.jsx):
// "All Images" clears every filter; "Search Results" shows whatever the
// chat's last library search found (there is no search box here -- search
// is done by asking the chat, see ChatWidget.jsx -- so this row is how to
// get back to those results after browsing elsewhere); "By Folder" filters
// by directory (via DirectoryTree, built from the photos' own paths); "By
// Individual" filters to photos containing a selected catalogued person;
// "By Tag" filters to photos with a selected tag attached; "By Trip"
// filters to one detected trip (TripTree, from GET /api/trips); "By Date"
// filters by the photo's created_at via a year -> month -> day tree
// (DateTree, built from the photos' own created_at the same way the
// folder tree is built from their filenames -- there's no dedicated
// "date" concept in the API either).
export default function Sidebar({
  open,
  photos,
  selectedDirectory,
  onSelectDirectory,
  individuals,
  individualGroups = [],
  selectedIndividual,
  onSelectIndividual,
  tags = [],
  selectedTag = null,
  onSelectTag = () => {},
  albums = [],
  selectedAlbum = null,
  onSelectAlbum = () => {},
  selectedType = null,
  onSelectType = () => {},
  selectedLocation = null,
  onSelectLocation = () => {},
  trips = [],
  selectedTrip = null,
  onSelectTrip = () => {},
  showOutings = false,
  onToggleOutings = () => {},
  selectedDate,
  onSelectDate,
  onAllImages,
  onManage,
  // How many photos the last chat search found; null before any search.
  searchResultCount = null,
  searchActive = false,
  onSearchResults = () => {},
  onClearSearch = () => {},
}) {
  // Manage is for admins only (the API refuses it to anyone else too).
  const { isAdmin } = useAuth();
  const tree = useMemo(() => buildTree(photos), [photos]);
  const individualSections = useMemo(
    () => buildIndividualSections(individuals, individualGroups),
    [individuals, individualGroups],
  );

  const unmatchedButton = (
    <button
      type="button"
      className={`sidebar-individual${
        selectedIndividual === UNMATCHED_INDIVIDUAL ? " directory-tree-item-active" : ""
      }`}
      onClick={() => onSelectIndividual(UNMATCHED_INDIVIDUAL)}
    >
      <span className="sidebar-individual-avatar sidebar-individual-initial" aria-hidden="true">
        ?
      </span>
      Unknown / Unmatched
    </button>
  );

  function renderIndividual(individual) {
    return (
      <li key={individual.id}>
        <button
          type="button"
          className={`sidebar-individual${selectedIndividual === individual.id ? " directory-tree-item-active" : ""}`}
          onClick={() => onSelectIndividual(individual.id)}
        >
          {individual.has_representative_thumbnail ? (
            <img className="sidebar-individual-avatar" src={individualThumbnailUrl(individual.id)} alt="" />
          ) : (
            // No tagged face yet: an initial stands in for the avatar.
            <span className="sidebar-individual-avatar sidebar-individual-initial" aria-hidden="true">
              {individual.name.trim().charAt(0).toUpperCase()}
            </span>
          )}
          {individual.name}
        </button>
      </li>
    );
  }
  const dateTree = useMemo(() => buildDateTree(photos), [photos]);
  const [foldersExpanded, setFoldersExpanded] = useState(false);
  const [individualsExpanded, setIndividualsExpanded] = useState(false);
  const [tagsExpanded, setTagsExpanded] = useState(false);
  const [albumsExpanded, setAlbumsExpanded] = useState(false);
  const locationTree = useMemo(() => buildLocationTree(photos), [photos]);
  const [locationsExpanded, setLocationsExpanded] = useState(false);
  const [mapOpen, setMapOpen] = useState(false);
  const [datesExpanded, setDatesExpanded] = useState(false);
  const [tripsExpanded, setTripsExpanded] = useState(false);
  const [typesExpanded, setTypesExpanded] = useState(false);
  const typeCounts = useMemo(() => {
    const movies = photos.filter(isVideo).length;
    return { video: movies, photo: photos.length - movies };
  }, [photos]);
  const shownTrips = useMemo(() => visibleTrips(trips, showOutings), [trips, showOutings]);
  const noFilter =
    selectedDirectory === null &&
    selectedIndividual === null &&
    selectedTag === null &&
    selectedAlbum === null &&
    selectedLocation === null &&
    selectedTrip === null &&
    selectedType === null &&
    selectedDate === null &&
    !searchActive;

  return (
    <aside className={`sidebar${open ? " sidebar-open" : ""}`}>
      <nav className="sidebar-tree">
        <button
          type="button"
          className={`sidebar-all-images${noFilter ? " sidebar-all-images-active" : ""}`}
          onClick={onAllImages}
          data-count={photos.length > 0 ? photos.length.toLocaleString() : undefined}
        >
          <Icon name="grid" />
          All Images
        </button>

        <div className="sidebar-search-row">
          <button
            type="button"
            className={`sidebar-all-images${searchActive ? " sidebar-all-images-active" : ""}`}
            onClick={onSearchResults}
            data-count={searchResultCount !== null ? searchResultCount.toLocaleString() : undefined}
          >
            <Icon name="search" />
            Search Results
          </button>
          {searchResultCount !== null && (
            <button
              type="button"
              className="sidebar-search-clear"
              onClick={onClearSearch}
              aria-label="Clear search results"
              title="Clear search results"
            >
              <span aria-hidden="true">{"\u00d7"}</span>
            </button>
          )}
        </div>

        <Section title="By Folder" icon="folder" expanded={foldersExpanded} onToggle={() => setFoldersExpanded((prev) => !prev)}>
          {/* A photo placed directly under the photos root (no "/" in its
              filename) has no segment to appear as in buildTree's nested
              map, so it would otherwise have no way to be selected from
              this tree at all -- unlike every subfolder, which always gets
              its own node. This fixed entry (selectedDirectory === "",
              distinct from null's "no filter") is the only way to narrow
              the grid to just those root-level photos, and it's always
              shown, even when the tree below is empty. */}
          <ul className="directory-tree">
            <li>
              <div
                className={`directory-tree-item${selectedDirectory === "" ? " directory-tree-item-active" : ""}`}
                data-count={tree.direct > 0 ? tree.direct.toLocaleString() : undefined}
              >
                <span className="directory-tree-toggle-spacer" aria-hidden="true" />
                <button type="button" className="directory-tree-label" onClick={() => onSelectDirectory("")}>
                  (Root)
                </button>
              </div>
            </li>
          </ul>
          <DirectoryTree
            node={tree}
            path={null}
            selectedDirectory={selectedDirectory}
            onSelectDirectory={onSelectDirectory}
          />
        </Section>

        <Section title="By Tag" icon="tag" expanded={tagsExpanded} onToggle={() => setTagsExpanded((prev) => !prev)}>
          {tags.length === 0 ? (
            <p className="sidebar-individuals-empty">No tags created yet.</p>
          ) : (
            <ul className="directory-tree">
              {tags.map((tag) => (
                <li key={tag.id}>
                  <div
                    className={`directory-tree-item${selectedTag === tag.id ? " directory-tree-item-active" : ""}`}
                    data-count={tag.photo_count > 0 ? tag.photo_count.toLocaleString() : undefined}
                  >
                    <span className="directory-tree-toggle-spacer" aria-hidden="true" />
                    <button type="button" className="directory-tree-label" onClick={() => onSelectTag(tag.id)}>
                      {tag.name}
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section
          title="By Album"
          icon="album"
          expanded={albumsExpanded}
          onToggle={() => setAlbumsExpanded((prev) => !prev)}
        >
          {albums.length === 0 ? (
            <p className="sidebar-individuals-empty">No albums created yet.</p>
          ) : (
            <ul className="directory-tree">
              {albums.map((album) => (
                <li key={album.id}>
                  <div
                    className={`directory-tree-item${selectedAlbum === album.id ? " directory-tree-item-active" : ""}`}
                    data-count={album.photo_count > 0 ? album.photo_count.toLocaleString() : undefined}
                  >
                    <span className="directory-tree-toggle-spacer" aria-hidden="true" />
                    <button type="button" className="directory-tree-label" onClick={() => onSelectAlbum(album.id)}>
                      {album.name}
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section
          title="By Individual"
          icon="person"
          expanded={individualsExpanded}
          onToggle={() => setIndividualsExpanded((prev) => !prev)}
        >
          <ul className="sidebar-individuals">
            {individuals.length === 0 && (
              <li>
                <p className="sidebar-individuals-empty">No individuals catalogued yet.</p>
              </li>
            )}
              {individualSections.sections.map(({ group, members }) => (
                <li key={`group-${group.id}`} className="sidebar-individual-group">
                  <p className="sidebar-individual-group-name">{group.name}</p>
                  <ul>{members.map(renderIndividual)}</ul>
                </li>
              ))}
              {individualSections.ungrouped.map(renderIndividual)}
            {individualSections.sections.length > 0 ? (
              <li className="sidebar-individual-group">
                <p className="sidebar-individual-group-name">OTHER</p>
                <ul>
                  <li>{unmatchedButton}</li>
                </ul>
              </li>
            ) : (
              <li>{unmatchedButton}</li>
            )}
          </ul>
        </Section>

        <Section
          title="By Location"
          icon="pin"
          expanded={locationsExpanded}
          onToggle={() => setLocationsExpanded((prev) => !prev)}
        >
          <div className="directory-tree-item">
            <span className="directory-tree-toggle-spacer" aria-hidden="true" />
            <button type="button" className="directory-tree-label" onClick={() => setMapOpen(true)}>
              {selectedLocation instanceof Set ? `Map selection (${selectedLocation.size})` : "Choose on map…"}
            </button>
          </div>
          <LocationTree node={locationTree} selectedLocation={selectedLocation} onSelectLocation={onSelectLocation} />
          {/* Always last: photos with no location_name. */}
          <ul className="directory-tree">
            <li>
              <div
                className={`directory-tree-item${selectedLocation === LOCATION_UNKNOWN ? " directory-tree-item-active" : ""}`}
                data-count={locationTree.unknown > 0 ? locationTree.unknown.toLocaleString() : undefined}
              >
                <span className="directory-tree-toggle-spacer" aria-hidden="true" />
                <button type="button" className="directory-tree-label" onClick={() => onSelectLocation(LOCATION_UNKNOWN)}>
                  Location Unknown
                </button>
              </div>
            </li>
          </ul>
        </Section>

        {mapOpen && (
          <LocationMapDialog
            photos={photos}
            initialSelection={selectedLocation instanceof Set ? selectedLocation : null}
            onClose={() => setMapOpen(false)}
            onApply={(ids) => {
              setMapOpen(false);
              onSelectLocation(ids);
            }}
          />
        )}

        <Section title="By Date" icon="calendar" expanded={datesExpanded} onToggle={() => setDatesExpanded((prev) => !prev)}>
          <DateTree node={dateTree} path={null} selectedDate={selectedDate} onSelectDate={onSelectDate} />
        </Section>

        <Section title="By Trip" icon="trip" expanded={tripsExpanded} onToggle={() => setTripsExpanded((prev) => !prev)}>
          <TripTree
            trips={shownTrips}
            hasTrips={trips.length > 0}
            selectedTrip={selectedTrip}
            onSelectTrip={onSelectTrip}
            showOutings={showOutings}
            onToggleOutings={onToggleOutings}
          />
        </Section>

        <Section title="By Type" icon="film" expanded={typesExpanded} onToggle={() => setTypesExpanded((prev) => !prev)}>
          <ul className="directory-tree">
            {[
              ["photo", "Photos"],
              ["video", "Movies"],
            ].map(([type, label]) => (
              <li key={type}>
                <div
                  className={`directory-tree-item${selectedType === type ? " directory-tree-item-active" : ""}`}
                  data-count={typeCounts[type] > 0 ? typeCounts[type].toLocaleString() : undefined}
                >
                  <span className="directory-tree-toggle-spacer" aria-hidden="true" />
                  <button type="button" className="directory-tree-label" onClick={() => onSelectType(type)}>
                    {label}
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </Section>
      </nav>

      {isAdmin && (
      <div className="sidebar-footer">
        <a
          href="#manage"
          className="sidebar-manage-link"
          onClick={(event) => {
            event.preventDefault();
            onManage();
          }}
        >
          <Icon name="sliders" />
          Manage
        </a>
      </div>
      )}
    </aside>
  );
}
