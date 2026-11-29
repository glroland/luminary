import { useEffect, useRef, useState } from "react";
import {
  faceThumbnailUrl,
  fetchIndividualFaces,
  fetchUnmatchedPhotoIds,
  individualThumbnailUrl,
  thumbnailUrl,
  untagFace,
} from "../api/client.js";
import { sortIndividuals } from "../individuals.js";

const UNMATCHED_BATCH = 48;

// Face correction for editors and admins: each existing individual's tagged
// faces, with remove (untag) and add (pick a photo with unmatched faces and
// tag in the viewer). Deliberately has no way to create, rename, delete or
// group individuals -- that stays on the admin's Manage page.
//
// `reloadKey` changes when the photo viewer closes (faces may have been
// tagged there), which re-fetches whatever this page is showing.
export default function FacesPage({ individuals, photos, onBack, onOpenPhoto, reloadKey = 0 }) {
  const [expandedIds, setExpandedIds] = useState(() => new Set());
  const [facesByIndividual, setFacesByIndividual] = useState({});
  const [addingFor, setAddingFor] = useState(null);
  const [unmatchedIds, setUnmatchedIds] = useState(null);
  const [unmatchedShown, setUnmatchedShown] = useState(UNMATCHED_BATCH);
  const [error, setError] = useState(null);
  // What the reload effect should re-fetch, without re-running on every change.
  const fetchedRef = useRef(new Set());

  function loadFaces(personId) {
    fetchedRef.current.add(personId);
    fetchIndividualFaces(personId)
      .then((faces) => setFacesByIndividual((prev) => ({ ...prev, [personId]: faces })))
      .catch((err) => setError(err.message));
  }

  function loadUnmatched() {
    fetchUnmatchedPhotoIds()
      .then(setUnmatchedIds)
      .catch((err) => setError(err.message));
  }

  useEffect(() => {
    if (reloadKey === 0) return;
    fetchedRef.current.forEach(loadFaces);
    if (addingFor) loadUnmatched();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reloadKey]);

  function toggleExpanded(personId) {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(personId)) {
        next.delete(personId);
      } else {
        next.add(personId);
        if (!(personId in facesByIndividual)) loadFaces(personId);
      }
      return next;
    });
  }

  function toggleAdd(personId) {
    if (addingFor === personId) {
      setAddingFor(null);
      return;
    }
    setAddingFor(personId);
    setUnmatchedShown(UNMATCHED_BATCH);
    loadUnmatched();
  }

  function handleUntag(personId, faceId) {
    untagFace(faceId)
      .then(() => {
        setFacesByIndividual((prev) => ({
          ...prev,
          [personId]: (prev[personId] ?? []).filter((face) => face.id !== faceId),
        }));
        setError(null);
      })
      .catch((err) => setError(err.message));
  }

  const ordered = sortIndividuals(individuals);
  const photoById = new Map(photos.map((photo) => [photo.id, photo]));
  const unmatchedPhotos = (unmatchedIds ?? []).map((id) => photoById.get(id)).filter(Boolean);

  return (
    <div className="management-page">
      <button type="button" className="management-back" onClick={onBack}>
        &larr; Back to gallery
      </button>

      <h2>Faces</h2>
      <p className="management-hint">
        Correct who is tagged in your photos. Remove a face that was matched to the wrong person, or add faces that
        are not matched yet. To tag a face, open a photo, press F to show its faces, then right-click and hold a face box and release over a name (or over Unmatch to remove its tag).
      </p>

      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}

      {ordered.length === 0 ? (
        <p className="empty-state">No individuals catalogued yet.</p>
      ) : (
        <ul className="management-individuals">
          {ordered.map((individual) => {
            const expanded = expandedIds.has(individual.id);
            const faces = facesByIndividual[individual.id];
            const adding = addingFor === individual.id;
            return (
              <li key={individual.id} className="management-individual">
                <div className="management-individual-header">
                  <button
                    type="button"
                    className="management-individual-chevron"
                    onClick={() => toggleExpanded(individual.id)}
                    aria-label={expanded ? `Collapse ${individual.name}` : `Expand ${individual.name}`}
                    aria-expanded={expanded}
                  >
                    {expanded ? "▾" : "▸"}
                  </button>
                  {individual.has_representative_thumbnail && (
                    <img className="management-individual-avatar" src={individualThumbnailUrl(individual.id)} alt="" />
                  )}
                  <span className="management-individual-name">
                    {individual.name}
                    {individual.kind === "pet" && <span className="management-pet-badge">pet</span>}
                  </span>
                  {individual.kind !== "pet" && (
                    <span className="management-individual-actions">
                      <button type="button" onClick={() => toggleAdd(individual.id)} aria-expanded={adding}>
                        {adding ? "Done adding" : `Add faces to ${individual.name}`}
                      </button>
                    </span>
                  )}
                </div>

                {adding && (
                  <div className="faces-page-add">
                    <p className="management-hint">
                      Photos with faces nobody is tagged in. Open one, press F to show its faces, right-click and hold
                      a face box, and release over {individual.name}.
                    </p>
                    {unmatchedIds === null ? (
                      <p>Loading…</p>
                    ) : unmatchedPhotos.length === 0 ? (
                      <p className="empty-state">No photos with unmatched faces.</p>
                    ) : (
                      <>
                        <div className="faces-page-unmatched">
                          {unmatchedPhotos.slice(0, unmatchedShown).map((photo) => (
                            <button
                              key={photo.id}
                              type="button"
                              className="faces-page-unmatched-photo"
                              onClick={() => onOpenPhoto(photo)}
                              title={photo.filename}
                            >
                              <img src={thumbnailUrl(photo.id, photo.rotation)} alt={photo.filename} loading="lazy" />
                            </button>
                          ))}
                        </div>
                        {unmatchedShown < unmatchedPhotos.length && (
                          <button type="button" onClick={() => setUnmatchedShown((n) => n + UNMATCHED_BATCH)}>
                            Show more
                          </button>
                        )}
                      </>
                    )}
                  </div>
                )}

                {expanded && (
                  <div className="management-individual-faces">
                    {faces === undefined ? (
                      <p>Loading…</p>
                    ) : faces.length === 0 ? (
                      <p className="empty-state">No faces tagged yet.</p>
                    ) : (
                      faces.map((face) => (
                        <div key={face.id} className="management-face">
                          <button
                            type="button"
                            className="management-face-image"
                            onClick={() => {
                              const photo = photoById.get(face.photo_id);
                              if (photo) onOpenPhoto(photo);
                            }}
                            title="Open the photo this face is in"
                          >
                            <img src={faceThumbnailUrl(face.id)} alt="" />
                          </button>
                          {face.tag_source === "auto" && (
                            <span className="management-face-auto-badge">
                              auto
                              {typeof face.match_confidence === "number" &&
                                ` - ${Math.round(face.match_confidence * 100)}%`}
                            </span>
                          )}
                          <button
                            type="button"
                            className="management-face-remove"
                            onClick={() => handleUntag(individual.id, face.id)}
                            aria-label={`Remove this tag from ${individual.name}`}
                          >
                            ×
                          </button>
                        </div>
                      ))
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
