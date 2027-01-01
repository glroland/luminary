import { useRef, useState } from "react";
import { faceThumbnailUrl } from "../api/client.js";

// Comparators for "To review". "date-desc" has none: it is the order received.
// Ties keep that order, and undated photos stay last in both date orders.
const SORTS = {
  "date-asc": (dateOf) => (a, b) => {
    const [first, second] = [dateOf(a), dateOf(b)];
    if (!first || !second) return Boolean(second) - Boolean(first);
    return first.localeCompare(second);
  },
  confidence: () => (a, b) => (b.match_confidence ?? 0) - (a.match_confidence ?? 0),
};

// One individual's faces on the Faces page: automatic matches still "To
// review" and "Confirmed" (manual) ones, each collapsible ("Confirmed" starts
// collapsed). Faces arrive newest photo first; "To review" can be re-sorted. An automatic
// match is confirmed with its ✓, in bulk from a selection, or by dragging it
// onto "Confirmed"; checkboxes and buttons cover touch screens, where dragging
// may not work. There is no un-confirm.
export default function FaceReview({ name, faces, dateOf, onOpen, onRemove, onConfirm }) {
  const [selection, setSelection] = useState(() => new Set());
  const [dropping, setDropping] = useState(false);
  const [reviewOpen, setReviewOpen] = useState(true);
  const [confirmedOpen, setConfirmedOpen] = useState(false);
  const [sort, setSort] = useState("date-desc");
  const anchorRef = useRef(null);
  // The ids being dragged. Held here, not in the DataTransfer, so only a drag
  // that started in this individual's own list can be dropped on it.
  const draggedRef = useRef(null);

  const toReview = faces.filter((face) => face.tag_source === "auto").sort(SORTS[sort]?.(dateOf));
  const confirmed = faces.filter((face) => face.tag_source !== "auto");
  // A selected face may since have been confirmed or removed.
  const selected = toReview.filter((face) => selection.has(face.id)).map((face) => face.id);
  const selectedSet = new Set(selected);

  function select(faceId, shiftKey) {
    const ids = toReview.map((face) => face.id);
    const from = ids.indexOf(anchorRef.current);
    const to = ids.indexOf(faceId);
    const next = new Set(selectedSet);
    if (shiftKey && from !== -1) {
      ids.slice(Math.min(from, to), Math.max(from, to) + 1).forEach((id) => next.add(id));
    } else {
      if (next.has(faceId)) next.delete(faceId);
      else next.add(faceId);
      anchorRef.current = faceId;
    }
    setSelection(next);
  }

  function confirm(faceIds) {
    setSelection(new Set(selected.filter((id) => !faceIds.includes(id))));
    onConfirm(faceIds);
  }

  function endDrag() {
    draggedRef.current = null;
    setDropping(false);
  }

  function renderFace(face) {
    const review = face.tag_source === "auto";
    const isSelected = selectedSet.has(face.id);
    return (
      <div
        key={face.id}
        className={`management-face${isSelected ? " faces-review-selected" : ""}`}
        draggable={review}
        onDragStart={(event) => {
          if (!review) return;
          draggedRef.current = isSelected ? selected : [face.id];
          // Firefox does not start a drag without data.
          event.dataTransfer?.setData("text/plain", face.id);
        }}
        onDragEnd={endDrag}
      >
        <button
          type="button"
          className="management-face-image"
          onClick={(event) => {
            if (review && (event.shiftKey || event.metaKey || event.ctrlKey)) select(face.id, event.shiftKey);
            else onOpen(face);
          }}
          title="Open the photo this face is in"
        >
          <img src={faceThumbnailUrl(face.id)} alt="" draggable={false} />
        </button>
        {review && (
          <>
            <input
              type="checkbox"
              className="faces-review-check"
              checked={isSelected}
              onChange={(event) => select(face.id, event.nativeEvent.shiftKey)}
              aria-label="Select this face"
            />
            <span className="management-face-auto-badge">
              auto
              {typeof face.match_confidence === "number" && ` - ${Math.round(face.match_confidence * 100)}%`}
            </span>
            <button
              type="button"
              className="faces-review-confirm"
              onClick={() => confirm([face.id])}
              aria-label={`Confirm this is ${name}`}
              title={`Confirm this is ${name}`}
            >
              ✓
            </button>
          </>
        )}
        <button
          type="button"
          className="management-face-remove"
          onClick={() => onRemove(face.id)}
          aria-label={`Remove this tag from ${name}`}
        >
          ×
        </button>
      </div>
    );
  }

  function renderHeading(title, count, open, setOpen) {
    return (
      <h3>
        <button type="button" className="faces-review-toggle" onClick={() => setOpen(!open)} aria-expanded={open}>
          <span aria-hidden="true">{open ? "▾" : "▸"}</span> {title} ({count})
        </button>
      </h3>
    );
  }

  return (
    <>
      <section className="faces-review-section" aria-label="To review">
        {renderHeading("To review", toReview.length, reviewOpen, setReviewOpen)}
        {!reviewOpen ? null : toReview.length === 0 ? (
          <p className="faces-page-status">Nothing to review.</p>
        ) : (
          <>
            <div className="faces-review-actions">
              <button type="button" onClick={() => confirm(selected)} disabled={selected.length === 0}>
                Confirm selected ({selected.length})
              </button>
              <button type="button" onClick={() => setSelection(new Set(toReview.map((face) => face.id)))}>
                Select all to review
              </button>
              <label className="sort-control">
                Sort by
                <select value={sort} onChange={(event) => setSort(event.target.value)}>
                  <option value="date-desc">Date (Descending)</option>
                  <option value="date-asc">Date (Ascending)</option>
                  <option value="confidence">Confidence</option>
                </select>
              </label>
            </div>
            <div className="management-individual-faces">{toReview.map(renderFace)}</div>
          </>
        )}
      </section>
      <section
        className={`faces-review-section${dropping ? " faces-review-drop-target" : ""}`}
        aria-label="Confirmed"
        onDragOver={(event) => {
          if (!draggedRef.current) return;
          event.preventDefault();
          setDropping(true);
        }}
        onDragLeave={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget)) setDropping(false);
        }}
        onDrop={(event) => {
          const faceIds = draggedRef.current;
          if (!faceIds) return;
          event.preventDefault();
          endDrag();
          confirm(faceIds);
        }}
      >
        {renderHeading("Confirmed", confirmed.length, confirmedOpen, setConfirmedOpen)}
        {confirmedOpen && <div className="management-individual-faces">{confirmed.map(renderFace)}</div>}
      </section>
    </>
  );
}
