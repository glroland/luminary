import { useEffect, useRef, useState } from "react";
import {
  confirmFaces,
  fetchIndividualFaces,
  fetchUnmatchedPhotoIds,
  individualThumbnailUrl,
  thumbnailUrl,
  untagFace,
} from "../api/client.js";
import { sortIndividuals } from "../individuals.js";
import FaceReview from "./FaceReview.jsx";

const UNMATCHED_BATCH = 48;

// Face correction for editors and admins: each existing individual's tagged
// faces, with confirm (see FaceReview.jsx), remove (untag) and add (pick a photo with unmatched faces and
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

  // Anything not confirmed (failed, or changed since it was listed) means the
  // list on screen is out of date, so it is fetched again.
  function handleConfirm(personId, faceIds) {
    confirmFaces(personId, faceIds)
      .then((confirmedIds) => {
        const confirmed = new Set(confirmedIds);
        setFacesByIndividual((prev) => ({
          ...prev,
          [personId]: (prev[personId] ?? []).map((face) =>
            confirmed.has(face.id) ? { ...face, tag_source: "manual", match_confidence: null } : face
          ),
        }));
        setError(null);
        if (confirmedIds.length < faceIds.length) loadFaces(personId);
      })
      .catch((err) => {
        setError(err.message);
        loadFaces(personId);
      });
  }

  const ordered = sortIndividuals(individuals);
  const photoById = new Map(photos.map((photo) => [photo.id, photo]));
  // Newest first; undated photos last.
  const unmatchedPhotos = (unmatchedIds ?? [])
    .map((id) => photoById.get(id))
    .filter(Boolean)
    .sort((a, b) => (b.created_at ?? "").localeCompare(a.created_at ?? ""));

  return (
    <div className="management-page">
      <button type="button" className="management-back" onClick={onBack}>
        &larr; Back to gallery
      </button>

      <h2>Faces</h2>
      <p className="management-hint">
        Correct who is tagged in your photos. Confirm the automatic matches that are right (✓, or drag them to
        Confirmed), remove a face that was matched to the wrong person, or add faces that are not matched yet. To tag a face, open a photo, press F to show its faces, then right-click and hold a face box and release over a name (or over Unmatch to remove its tag).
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
                              <img src={thumbnailUrl(photo.id, photo.rotation, photo.checksum)} alt={photo.filename} loading="lazy" />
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

                {expanded &&
                  (faces === undefined ? (
                    <p className="faces-page-status">Loading…</p>
                  ) : faces.length === 0 ? (
                    <p className="empty-state">No faces tagged yet.</p>
                  ) : (
                    <FaceReview
                      name={individual.name}
                      faces={faces}
                      dateOf={(face) => photoById.get(face.photo_id)?.created_at}
                      onOpen={(face) => {
                        const photo = photoById.get(face.photo_id);
                        if (photo) onOpenPhoto(photo);
                      }}
                      onRemove={(faceId) => handleUntag(individual.id, faceId)}
                      onConfirm={(faceIds) => handleConfirm(individual.id, faceIds)}
                    />
                  ))}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
