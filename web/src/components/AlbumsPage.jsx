import { useEffect, useState } from "react";
import {
  createAlbumToken,
  deleteAlbumToken,
  fetchAlbumManualPhotoIds,
  fetchAlbumTokens,
  thumbnailUrl,
  updateAlbumToken,
} from "../api/client.js";
import { albumTree, parentChoices } from "../albums.js";
import { useAuth } from "../auth.jsx";
import { displayUrl } from "./DisplayPage.jsx";

// Album management for editors and admins. Each album expands to the photos
// that were added to it *by hand*, each with a "×" that removes it from the
// album (never from the library). Photos that are in an album because of its
// tags, individuals or dates aren't listed: change those rules here or in the
// album's header ("Open album" -> "Edit album"). Albums are created here
// (empty, by name) or from the gallery's right-click menu ("Add to album…"
// -> a new name).
//
// Each expanded album also sets how long a remote display shows each image
// ("slideshow interval", in minutes) and, for admins, lists the access tokens
// that let a phone/tablet app fetch random images from it, and its tag and
// individual rules: entries to include (their photos join the album) and to
// exclude (their photos are kept out unless an included tag selects them -- an
// album with only exclusions is the whole library minus those).
//
// `onCreateAlbum(name)`, `onRemovePhotos(albumId, photoIds)` and
// `onUpdateAlbum(albumId, patch)` return promises; a rejection's message is shown at the top.
// `onOpenAlbum(albumId)` shows the album in the gallery.
export default function AlbumsPage({
  albums,
  photos,
  tags = [],
  individuals = [],
  onBack,
  onOpenPhoto,
  onOpenAlbum,
  onCreateAlbum,
  onRemovePhotos,
  onUpdateAlbum,
}) {
  const { isAdmin } = useAuth();
  const [expandedIds, setExpandedIds] = useState(() => new Set());
  // album id -> hand-added photo ids. A key's absence means "not fetched yet",
  // distinct from an empty array.
  const [manualByAlbum, setManualByAlbum] = useState({});
  const [error, setError] = useState(null);
  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);

  async function handleCreate(event) {
    event.preventDefault();
    const name = newName.trim();
    if (!name) return;
    setCreating(true);
    try {
      await onCreateAlbum(name);
      setNewName("");
      setError(null);
    } catch (err) {
      setError(err.message);
    } finally {
      setCreating(false);
    }
  }

  async function handleRotationChange(albumId, minutes) {
    try {
      await onUpdateAlbum(albumId, { rotation_minutes: minutes });
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleDefaultChange(albumId, isDefault) {
    try {
      await onUpdateAlbum(albumId, { is_default: isDefault });
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleInternalChange(albumId, isInternal) {
    try {
      await onUpdateAlbum(albumId, { is_internal: isInternal });
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleRulesChange(albumId, patch) {
    try {
      await onUpdateAlbum(albumId, patch);
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleTransitionChange(albumId, transition) {
    try {
      await onUpdateAlbum(albumId, { transition });
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }

  function toggleExpanded(albumId) {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(albumId)) {
        next.delete(albumId);
      } else {
        next.add(albumId);
        fetchAlbumManualPhotoIds(albumId)
          .then((ids) => setManualByAlbum((current) => ({ ...current, [albumId]: ids })))
          .catch((err) => setError(err.message));
      }
      return next;
    });
  }

  async function handleRemove(albumId, photoId) {
    try {
      await onRemovePhotos(albumId, [photoId]);
      setManualByAlbum((prev) => ({ ...prev, [albumId]: (prev[albumId] ?? []).filter((id) => id !== photoId) }));
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }

  const photoById = new Map(photos.map((photo) => [photo.id, photo]));

  return (
    <div className="management-page albums-page">
      <button type="button" className="management-back" onClick={onBack}>
        &larr; Back to gallery
      </button>

      <h2>Albums</h2>

      <form className="management-add-person" onSubmit={handleCreate}>
        <input
          type="text"
          value={newName}
          onChange={(event) => setNewName(event.target.value)}
          placeholder="New album name…"
          aria-label="New album name"
        />
        <button type="submit" disabled={!newName.trim() || creating}>
          Create album
        </button>
      </form>

      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}

      {albums.length === 0 ? (
        <p className="empty-state">
          No albums yet. Create one above, or right-click photos in the gallery and choose <em>Add to album…</em>.
        </p>
      ) : (
        <>
          <p className="management-hint albums-intro">
            The default album, if you set one, is what the gallery shows when the page first loads. Expand an
            album to set its slideshow options, include or exclude tags and individuals, or remove photos you added by hand.
            To add photos, right-click them in the gallery and choose <em>Add to album…</em>; to include photos by
            date, use <em>Open album</em> &rarr; <em>Edit album</em>.
          </p>
          <ul className="management-individuals">
            {albumTree(albums).map(({ album, depth }) => {
              const parent = albums.find((item) => item.id === album.parent_id);
              const expanded = expandedIds.has(album.id);
              const ids = manualByAlbum[album.id];
              return (
                <li
                  key={album.id}
                  className="management-individual"
                  style={depth ? { marginLeft: `${depth * 1.5}rem` } : undefined}
                >
                  <div className="management-individual-header">
                    <button
                      type="button"
                      className="management-individual-chevron album-card-chevron"
                      onClick={() => toggleExpanded(album.id)}
                      aria-label={expanded ? `Collapse ${album.name}` : `Expand ${album.name}`}
                      aria-expanded={expanded}
                    >
                      ›
                    </button>
                    <div className="album-card-title">
                      <div className="album-card-name-row">
                        <span className="management-individual-name" title={album.name}>
                          {album.name}
                        </span>
                        {album.is_default && <span className="management-album-default-badge">default</span>}
                        {album.is_internal && <span className="management-album-default-badge">internal</span>}
                      </div>
                      <span className="management-hint">
                        {album.photo_count.toLocaleString()} {album.photo_count === 1 ? "photo" : "photos"},{" "}
                        {album.manual_photo_count.toLocaleString()} added by hand
                      </span>
                      {parent && <span className="management-hint">Inherits from {parent.name}</span>}
                    </div>
                    <span className="management-individual-actions">
                      <button type="button" onClick={() => onOpenAlbum(album.id)}>
                        Open album
                      </button>
                      {!album.is_internal && (
                        <button
                          type="button"
                          onClick={() => handleDefaultChange(album.id, !album.is_default)}
                          aria-label={album.is_default ? `Remove ${album.name} as default` : `Set ${album.name} as default`}
                        >
                          {album.is_default ? "Remove default" : "Set as default"}
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => handleInternalChange(album.id, !album.is_internal)}
                        aria-label={album.is_internal ? `Show ${album.name} in menus` : `Make ${album.name} internal`}
                        title="Internal albums are left out of the sidebar and the iPhone app"
                      >
                        {album.is_internal ? "Show in menus" : "Make internal"}
                      </button>
                    </span>
                  </div>

                  {expanded && (
                    <div className="album-card-body">
                      <ParentSection
                        album={album}
                        albums={albums}
                        onChange={(parentId) => handleRulesChange(album.id, { parent_id: parentId })}
                      />
                      <RuleSection
                        album={album}
                        items={tags}
                        kind={TAG_RULES}
                        onChange={(patch) => handleRulesChange(album.id, patch)}
                      />
                      <RuleSection
                        album={album}
                        items={individuals}
                        kind={INDIVIDUAL_RULES}
                        onChange={(patch) => handleRulesChange(album.id, patch)}
                      />

                      <section className="album-section">
                        <h3>Photos added by hand</h3>
                        {ids === undefined ? (
                          <p className="management-hint">Loading…</p>
                        ) : ids.length === 0 ? (
                          <p className="management-hint">No photos added by hand.</p>
                        ) : (
                          <div className="album-photos">
                            {ids.map((photoId) => {
                              const photo = photoById.get(photoId);
                              return (
                                <div key={photoId} className="management-face">
                                  <button
                                    type="button"
                                    className="management-face-image"
                                    onClick={() => photo && onOpenPhoto(photo)}
                                    title={photo?.filename ?? photoId}
                                  >
                                    <img src={thumbnailUrl(photoId, photo?.rotation, photo?.checksum)} alt={photo?.filename ?? ""} />
                                  </button>
                                  <button
                                    type="button"
                                    className="management-face-remove"
                                    onClick={() => handleRemove(album.id, photoId)}
                                    aria-label={`Remove ${photo?.filename ?? "this photo"} from ${album.name}`}
                                  >
                                    ×
                                  </button>
                                </div>
                              );
                            })}
                          </div>
                        )}
                      </section>

                      <section className="album-section">
                        <h3>Slideshow</h3>
                        <RotationControl album={album} onChange={(minutes) => handleRotationChange(album.id, minutes)} />
                        <TransitionControl
                          album={album}
                          onChange={(transition) => handleTransitionChange(album.id, transition)}
                        />
                      </section>

                      {isAdmin && <TokenSection album={album} onError={setError} />}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        </>
      )}
    </div>
  );
}

// Which album this one takes its rules from, if any.
function ParentSection({ album, albums, onChange }) {
  return (
    <section className="album-section" aria-label="Parent album">
      <h3>Parent album</h3>
      <div className="album-setting">
        <label>
          <span className="album-setting-label">Inherit rules from</span>
          <select
            value={album.parent_id ?? ""}
            aria-label={`Parent album of ${album.name}`}
            onChange={(event) => onChange(event.target.value || null)}
          >
            <option value="">None</option>
            {parentChoices(album, albums).map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
        </label>
        <p className="management-hint">
          Tags, individuals and dates are inherited; photos added by hand are not. Where the two conflict, this
          album&apos;s rule wins.
        </p>
      </div>
    </section>
  );
}

// "Show each image for [15] minutes". Saved on blur or Enter; an invalid
// entry snaps back to the album's current value.
function RotationControl({ album, onChange }) {
  const [draft, setDraft] = useState(String(album.rotation_minutes ?? 15));
  const [lastSaved, setLastSaved] = useState(album.rotation_minutes ?? 15);
  if ((album.rotation_minutes ?? 15) !== lastSaved) {
    setLastSaved(album.rotation_minutes ?? 15);
    setDraft(String(album.rotation_minutes ?? 15));
  }

  function commit() {
    const minutes = Number(draft);
    if (!Number.isInteger(minutes) || minutes < 1 || minutes > 1440) {
      setDraft(String(lastSaved));
      return;
    }
    if (minutes !== lastSaved) onChange(minutes);
  }

  return (
    <div className="album-setting">
      <label>
        <span className="album-setting-label">Show each image for</span>
        <input
          type="number"
          min="1"
          max="1440"
          step="1"
          value={draft}
          aria-label={`Minutes to show each image from ${album.name}`}
          onChange={(event) => setDraft(event.target.value)}
          onBlur={commit}
          onKeyDown={(event) => event.key === "Enter" && commit()}
        />
        minutes
      </label>
      <p className="management-hint">Used by remote displays (the phone and tablet apps).</p>
    </div>
  );
}

// What differs between the two kinds of rule an album has.
const TAG_RULES = {
  heading: "Tags",
  noun: "tag",
  plural: "tags",
  includeKey: "tag_ids",
  excludeKey: "excluded_tag_ids",
  matchKey: "tag_match",
  removeNoun: { include: "tag", exclude: "exclusion" },
  emptyText: "No tags created yet.",
};
const INDIVIDUAL_RULES = {
  heading: "Individuals",
  noun: "individual",
  plural: "individuals",
  includeKey: "individual_ids",
  excludeKey: "excluded_individual_ids",
  matchKey: "individual_match",
  removeNoun: { include: "individual", exclude: "excluded individual" },
  emptyText: "No individuals catalogued yet.",
};

// One kind of album rule (tags or individuals): included and excluded entries
// as removable chips, and a picker to add one as either. Every change saves
// at once as a patch of both lists (an entry is in at most one of them).
function RuleSection({ album, items, kind, onChange }) {
  const [itemId, setItemId] = useState("");
  const [mode, setMode] = useState("include");
  const included = album[kind.includeKey] ?? [];
  const excluded = album[kind.excludeKey] ?? [];
  const nameOf = (id) => items.find((item) => item.id === id)?.name ?? id;
  const available = items.filter((item) => !included.includes(item.id) && !excluded.includes(item.id));

  function save(nextIncluded, nextExcluded) {
    onChange({ [kind.includeKey]: nextIncluded, [kind.excludeKey]: nextExcluded });
  }

  function handleAdd(event) {
    event.preventDefault();
    if (!itemId) return;
    if (mode === "exclude") save(included, [...excluded, itemId]);
    else save([...included, itemId], excluded);
    setItemId("");
  }

  function chips(ids, ruleMode) {
    return ids.map((id) => (
      <span key={id} className={`album-tag-chip album-tag-chip-${ruleMode}`}>
        {ruleMode === "exclude" ? "not " : ""}
        {nameOf(id)}
        <button
          type="button"
          onClick={() =>
            ruleMode === "exclude"
              ? save(included, excluded.filter((other) => other !== id))
              : save(included.filter((other) => other !== id), excluded)
          }
          aria-label={`Remove ${kind.removeNoun[ruleMode]} ${nameOf(id)} from ${album.name}`}
        >
          ×
        </button>
      </span>
    ));
  }

  return (
    <section className="album-section" aria-label={kind.heading}>
      <h3>{kind.heading}</h3>
      <div className="album-tag-chips">
        {included.length === 0 && excluded.length === 0 ? (
          <span className="management-hint">No {kind.noun} rules.</span>
        ) : (
          <>
            {chips(included, "include")}
            {chips(excluded, "exclude")}
          </>
        )}
      </div>
      {(included.length > 1 || album[kind.matchKey] === "always") && (
        <p className="management-hint">
          Included {kind.plural} match {album[kind.matchKey] === "all" ? "all" : "any"} of them
          {album[kind.matchKey] === "always" ? ", even if excluded" : ""} (change in <em>Edit album</em>).
        </p>
      )}
      {items.length === 0 ? (
        <p className="management-hint">{kind.emptyText}</p>
      ) : (
        <form className="album-tag-add" onSubmit={handleAdd}>
          <select
            value={itemId}
            onChange={(event) => setItemId(event.target.value)}
            aria-label={`${kind.heading.slice(0, -1)} to add to ${album.name}`}
          >
            <option value="">Choose {kind === TAG_RULES ? "a tag" : "an individual"}…</option>
            {available.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
          <select
            value={mode}
            onChange={(event) => setMode(event.target.value)}
            aria-label={`Include or exclude ${kind.noun} for ${album.name}`}
          >
            <option value="include">Include</option>
            <option value="exclude">Exclude</option>
          </select>
          <button type="submit" disabled={!itemId} aria-label={`Add ${kind.noun} to ${album.name}`}>
            Add
          </button>
        </form>
      )}
    </section>
  );
}

const TRANSITIONS = [
  ["fade", "Fade"],
  ["fade_through_black", "Fade through black"],
  ["slide", "Slide"],
  ["zoom", "Zoom"],
  ["random", "Random"],
];

// How remote displays change from one image to the next.
function TransitionControl({ album, onChange }) {
  return (
    <div className="album-setting">
      <label>
        <span className="album-setting-label">Transition</span>
        <select
          value={album.transition ?? "fade"}
          aria-label={`Transition for ${album.name}`}
          onChange={(event) => onChange(event.target.value)}
        >
          {TRANSITIONS.map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </select>
      </label>
      <p className="management-hint">Used by the Android slideshow app.</p>
    </div>
  );
}

// Remote access: tokens a display presents to fetch random images from this
// album. "Add token" fills in a random token the admin may edit before saving.
function TokenSection({ album, onError }) {
  // undefined = not fetched yet.
  const [tokens, setTokens] = useState(undefined);
  const [adding, setAdding] = useState(null); // {token, label} while the add form is open
  const [editing, setEditing] = useState(null); // {original, token, label}

  useEffect(() => {
    let cancelled = false;
    fetchAlbumTokens(album.id)
      .then((list) => !cancelled && setTokens(list))
      .catch((err) => !cancelled && onError(err.message));
    return () => {
      cancelled = true;
    };
  }, [album.id, onError]);

  async function run(action) {
    try {
      await action();
      onError(null);
    } catch (err) {
      onError(err.message);
    }
  }

  const startAdding = () => setAdding({ token: randomToken(), label: "" });

  const saveAdd = () =>
    run(async () => {
      const created = await createAlbumToken(album.id, { token: adding.token.trim(), label: adding.label });
      setTokens((prev) => [...(prev ?? []), created]);
      setAdding(null);
    });

  const saveEdit = () =>
    run(async () => {
      const updated = await updateAlbumToken(album.id, editing.original, {
        token: editing.token.trim(),
        label: editing.label,
      });
      setTokens((prev) => prev.map((t) => (t.token === editing.original ? updated : t)));
      setEditing(null);
    });

  // The default token can't be deleted, so a leaked link is revoked by swapping its text.
  const regenerate = (entry) =>
    run(async () => {
      const updated = await updateAlbumToken(album.id, entry.token, { token: randomToken() });
      setTokens((prev) => prev.map((t) => (t.token === entry.token ? updated : t)));
    });

  const remove = (token) =>
    run(async () => {
      await deleteAlbumToken(album.id, token);
      setTokens((prev) => prev.filter((t) => t.token !== token));
    });

  return (
    <section className="album-section">
      <h3>Remote access</h3>
      <p className="management-hint">
        &ldquo;Open display&rdquo; shows the album full screen in a new tab, and &ldquo;Copy link&rdquo; copies
        that page&apos;s address to share. <strong>Anyone with the link can view this album</strong> until you
        regenerate or delete its token.
      </p>
      <details className="album-token-help">
        <summary>Using a token from an app</summary>
        <p className="management-hint">
          A display presents a token as <code>Authorization: Bearer &lt;token&gt;</code> to{" "}
          <code>GET /api/remote/album/image</code> to get a random image from this album. A token opens nothing
          else. Tokens are 16–128 letters, digits, - or _. Every album has a default token, which can be
          regenerated but not deleted.
        </p>
      </details>
      {tokens === undefined ? (
        <p className="management-hint">Loading…</p>
      ) : tokens.length === 0 && !adding ? (
        <p className="management-hint">No tokens yet.</p>
      ) : (
        <ul className="album-tokens">
          {tokens.map((entry) =>
            editing?.original === entry.token ? (
              <li key={entry.token} className="album-token">
                <TokenFields
                  value={editing}
                  onChange={setEditing}
                  onSave={saveEdit}
                  onCancel={() => setEditing(null)}
                  saveLabel="Save"
                />
              </li>
            ) : (
              <li key={entry.token} className="album-token">
                <div className="album-token-title">
                  <span className="album-token-label">
                    {entry.label || (entry.is_default ? "Default link" : "Unlabelled")}
                  </span>
                  {entry.is_default ? <span className="management-album-default-badge">default</span> : null}
                  <span className="management-hint album-token-used">
                    {entry.last_used_at ? `last used ${new Date(entry.last_used_at).toLocaleString()}` : "never used"}
                  </span>
                </div>
                <code className="album-token-value" title={entry.token}>
                  {entry.token}
                </code>
                <div className="management-individual-actions album-token-actions">
                  <a
                    href={displayUrl(entry.token)}
                    target="_blank"
                    rel="noopener noreferrer"
                    aria-label={`Open display for token ${entry.token}`}
                  >
                    Open display
                  </a>
                  <button
                    type="button"
                    onClick={() => navigator.clipboard?.writeText(displayUrl(entry.token))}
                    aria-label={`Copy link for token ${entry.token}`}
                  >
                    Copy link
                  </button>
                  <button
                    type="button"
                    onClick={() => navigator.clipboard?.writeText(entry.token)}
                    aria-label={`Copy token ${entry.token}`}
                  >
                    Copy token
                  </button>
                  <button
                    type="button"
                    onClick={() => setEditing({ original: entry.token, token: entry.token, label: entry.label ?? "" })}
                    aria-label={`Edit token ${entry.token}`}
                  >
                    Edit
                  </button>
                  {entry.is_default ? (
                    <button type="button" onClick={() => regenerate(entry)} aria-label={`Regenerate token ${entry.token}`}>
                      Regenerate
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="management-delete"
                      onClick={() => remove(entry.token)}
                      aria-label={`Delete token ${entry.token}`}
                    >
                      Delete
                    </button>
                  )}
                </div>
              </li>
            ),
          )}
        </ul>
      )}
      {adding ? (
        <div className="album-token">
          <TokenFields
            value={adding}
            onChange={setAdding}
            onSave={saveAdd}
            onCancel={() => setAdding(null)}
            saveLabel="Create token"
          />
        </div>
      ) : (
        <button type="button" className="album-button" onClick={startAdding}>
          Add token
        </button>
      )}
    </section>
  );
}

function TokenFields({ value, onChange, onSave, onCancel, saveLabel }) {
  return (
    <div className="album-token-fields">
      <input
        type="text"
        className="album-token-input"
        value={value.token}
        aria-label="Token"
        onChange={(event) => onChange({ ...value, token: event.target.value })}
      />
      <input
        type="text"
        value={value.label}
        placeholder="Label (e.g. kitchen tablet)"
        aria-label="Token label"
        maxLength={100}
        onChange={(event) => onChange({ ...value, label: event.target.value })}
      />
      <div className="management-individual-actions">
        <button type="button" className="album-button-primary" onClick={onSave}>
          {saveLabel}
        </button>
        <button type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

// 32 URL-safe characters from the browser's CSPRNG (the server would make one
// too, but showing it first lets the admin edit it before it is saved).
function randomToken() {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
  const bytes = crypto.getRandomValues(new Uint8Array(32));
  return Array.from(bytes, (b) => alphabet[b % 64]).join("");
}
