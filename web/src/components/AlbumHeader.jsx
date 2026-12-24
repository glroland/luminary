import { useState } from "react";
import { parentChoices } from "../albums.js";

// Banner above a selected album's gallery: its name and a one-line summary
// of what it contains. Editors and admins also get an "Edit album" panel:
// name, tags and individuals (each off, included or excluded; included ones
// with an any/all choice) and an inclusive date range. An exclusion
// keeps its photos out of the album unless an included tag selects them. Manually added photos are not
// edited here -- they are added and removed from the gallery's right-click
// menu.
//
// An album can inherit another's rules (`albums` supplies the choices); the
// fields below are only its own, which win where the two conflict.
//
// `onSave(patch)` and `onDelete()` return promises; a rejection's message is
// shown in the panel, which stays open. Omit them for a read-only banner.
function describe(album, tags, individuals, albums) {
  const parts = [];
  const parent = albums.find((item) => item.id === album.parent_id);
  if (parent) {
    parts.push(`inherits from ${parent.name}`);
  }
  if (album.manual_photo_count > 0) {
    parts.push(`${album.manual_photo_count.toLocaleString()} added by hand`);
  }
  const names = (ids, list) => ids.map((id) => list.find((item) => item.id === id)?.name).filter(Boolean);
  const tagNames = names(album.tag_ids, tags);
  if (tagNames.length > 0) {
    parts.push(`${album.tag_match === "all" ? "all tags" : "any tag"}: ${tagNames.join(", ")}`);
  }
  const excludedNames = names(album.excluded_tag_ids ?? [], tags);
  if (excludedNames.length > 0) {
    parts.push(`excluding tags: ${excludedNames.join(", ")}`);
  }
  const personNames = names(album.individual_ids, individuals);
  if (personNames.length > 0) {
    const match = { all: "all of", always: "always any of" }[album.individual_match] ?? "any of";
    parts.push(`${match}: ${personNames.join(", ")}`);
  }
  const excludedPeople = names(album.excluded_individual_ids ?? [], individuals);
  if (excludedPeople.length > 0) {
    parts.push(`excluding people: ${excludedPeople.join(", ")}`);
  }
  if (album.date_from || album.date_to) {
    parts.push(`dates ${album.date_from ?? "…"} to ${album.date_to ?? "…"}`);
  }
  return parts.length > 0 ? parts.join(" · ") : "Empty — add photos, tags, individuals or dates.";
}

function ruleMode(id, included, excluded) {
  if (included.includes(id)) return "include";
  if (excluded.includes(id)) return "exclude";
  return "off";
}

// One labelled off/include/exclude picker per tag or individual.
function RuleChoices({ items, included, excluded, setIncluded, setExcluded }) {
  return items.map((item) => (
    <label key={item.id}>
      {item.name}{" "}
      <select
        value={ruleMode(item.id, included, excluded)}
        onChange={(event) => {
          const mode = event.target.value;
          const update = (wanted) => (prev) => {
            const rest = prev.filter((id) => id !== item.id);
            return mode === wanted ? [...rest, item.id] : rest;
          };
          setIncluded(update("include"));
          setExcluded(update("exclude"));
        }}
      >
        <option value="off">—</option>
        <option value="include">include</option>
        <option value="exclude">exclude</option>
      </select>
    </label>
  ));
}

export default function AlbumHeader({ album, tags = [], individuals = [], albums = [], onSave, onDelete }) {
  const [editing, setEditing] = useState(false);
  const [name, setName] = useState(album.name);
  const [parentId, setParentId] = useState(album.parent_id ?? "");
  const [dateFrom, setDateFrom] = useState(album.date_from ?? "");
  const [dateTo, setDateTo] = useState(album.date_to ?? "");
  const [tagIds, setTagIds] = useState(album.tag_ids);
  const [excludedTagIds, setExcludedTagIds] = useState(album.excluded_tag_ids ?? []);
  const [tagMatch, setTagMatch] = useState(album.tag_match);
  const [individualIds, setIndividualIds] = useState(album.individual_ids);
  const [excludedIndividualIds, setExcludedIndividualIds] = useState(album.excluded_individual_ids ?? []);
  const [individualMatch, setIndividualMatch] = useState(album.individual_match);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);

  function open() {
    // Start from the saved album, not from an abandoned earlier edit.
    setName(album.name);
    setParentId(album.parent_id ?? "");
    setDateFrom(album.date_from ?? "");
    setDateTo(album.date_to ?? "");
    setTagIds(album.tag_ids);
    setExcludedTagIds(album.excluded_tag_ids ?? []);
    setTagMatch(album.tag_match);
    setIndividualIds(album.individual_ids);
    setExcludedIndividualIds(album.excluded_individual_ids ?? []);
    setIndividualMatch(album.individual_match);
    setConfirmDelete(false);
    setError(null);
    setEditing(true);
  }

  async function run(action, closeAfter) {
    setBusy(true);
    setError(null);
    try {
      await action();
      if (closeAfter) setEditing(false);
    } catch (err) {
      setError(err.message);
      setBusy(false);
      return;
    }
    setBusy(false);
  }

  function handleSubmit(event) {
    event.preventDefault();
    if (dateFrom && dateTo && dateTo < dateFrom) {
      setError("The end date must not be before the start date.");
      return;
    }
    run(
      () =>
        onSave({
          name: name.trim(),
          parent_id: parentId || null,
          date_from: dateFrom || null,
          date_to: dateTo || null,
          tag_ids: tagIds,
          excluded_tag_ids: excludedTagIds,
          tag_match: tagMatch,
          individual_ids: individualIds,
          excluded_individual_ids: excludedIndividualIds,
          individual_match: individualMatch,
        }),
      true
    );
  }

  return (
    <section className="album-header" aria-label="Album">
      <div className="album-header-top">
        <h2>{album.name}</h2>
        <span className="album-header-summary">
          {album.photo_count.toLocaleString()} {album.photo_count === 1 ? "photo" : "photos"} ·{" "}
          {describe(album, tags, individuals, albums)}
        </span>
        {onSave && !editing && (
          <button type="button" onClick={open}>
            Edit album
          </button>
        )}
      </div>

      {editing && (
        <form className="album-form" onSubmit={handleSubmit}>
          <label>
            Name{" "}
            <input type="text" value={name} onChange={(event) => setName(event.target.value)} required />
          </label>

          <label>
            Inherit rules from{" "}
            <select value={parentId} onChange={(event) => setParentId(event.target.value)}>
              <option value="">— no parent album —</option>
              {parentChoices(album, albums).map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </select>
          </label>

          <fieldset>
            <legend>Dates (inclusive; leave blank for no limit)</legend>
            <div className="album-form-dates">
              <label>
                From <input type="date" value={dateFrom} onChange={(event) => setDateFrom(event.target.value)} />
              </label>
              <label>
                To <input type="date" value={dateTo} onChange={(event) => setDateTo(event.target.value)} />
              </label>
            </div>
          </fieldset>

          <fieldset>
            <legend>Tags</legend>
            <label>
              Match{" "}
              <select value={tagMatch} onChange={(event) => setTagMatch(event.target.value)}>
                <option value="any">any included tag</option>
                <option value="all">all included tags</option>
              </select>
            </label>
            <div className="album-form-choices">
              {tags.length === 0 && <span>No tags created yet.</span>}
              <RuleChoices
                items={tags}
                included={tagIds}
                excluded={excludedTagIds}
                setIncluded={setTagIds}
                setExcluded={setExcludedTagIds}
              />
            </div>
          </fieldset>

          <fieldset>
            <legend>Individuals</legend>
            <label>
              Match{" "}
              <select value={individualMatch} onChange={(event) => setIndividualMatch(event.target.value)}>
                <option value="any">any included individual</option>
                <option value="all">all included individuals</option>
                <option value="always">any included individual, even if excluded</option>
              </select>
            </label>
            <div className="album-form-choices">
              {individuals.length === 0 && <span>No individuals catalogued yet.</span>}
              <RuleChoices
                items={individuals}
                included={individualIds}
                excluded={excludedIndividualIds}
                setIncluded={setIndividualIds}
                setExcluded={setExcludedIndividualIds}
              />
            </div>
          </fieldset>

          {error && (
            <p className="album-error" role="alert">
              {error}
            </p>
          )}
          <div className="album-form-actions">
            <button type="submit" disabled={busy || !name.trim()}>
              Save
            </button>
            <button type="button" onClick={() => setEditing(false)} disabled={busy}>
              Cancel
            </button>
            {onDelete &&
              (confirmDelete ? (
                <button type="button" onClick={() => run(() => onDelete(), false)} disabled={busy}>
                  Really delete this album?
                </button>
              ) : (
                <button type="button" onClick={() => setConfirmDelete(true)} disabled={busy}>
                  Delete album
                </button>
              ))}
          </div>
        </form>
      )}
    </section>
  );
}
