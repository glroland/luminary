import { useState } from "react";
import { fetchAlbumManualPhotoIds, thumbnailUrl } from "../api/client.js";

// Album management for editors and admins. Each album expands to the photos
// that were added to it *by hand*, each with a "×" that removes it from the
// album (never from the library). Photos that are in an album because of its
// tags, individuals or dates aren't listed: change those rules in the
// album's header ("Open album" -> "Edit album"). Albums are created from
// the gallery's right-click menu ("Add to album…" -> a new name).
//
// `onRemovePhotos(albumId, photoIds)` returns a promise; a rejection's
// message is shown at the top. `onOpenAlbum(albumId)` shows it in the gallery.
export default function AlbumsPage({ albums, photos, onBack, onOpenPhoto, onOpenAlbum, onRemovePhotos }) {
  const [expandedIds, setExpandedIds] = useState(() => new Set());
  // album id -> hand-added photo ids. A key's absence means "not fetched yet",
  // distinct from an empty array.
  const [manualByAlbum, setManualByAlbum] = useState({});
  const [error, setError] = useState(null);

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
    <div className="management-page">
      <button type="button" className="management-back" onClick={onBack}>
        &larr; Back to gallery
      </button>

      <h2>Albums</h2>
      <p className="management-hint">
        Remove photos that were added to an album by hand. Photos that are in an album because of its tags,
        individuals or dates aren&apos;t listed here; change those under <em>Open album</em> &rarr;{" "}
        <em>Edit album</em>. To create an album or add photos, right-click photos in the gallery and choose{" "}
        <em>Add to album…</em>.
      </p>

      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}

      {albums.length === 0 ? (
        <p className="empty-state">No albums created yet.</p>
      ) : (
        <ul className="management-individuals">
          {albums.map((album) => {
            const expanded = expandedIds.has(album.id);
            const ids = manualByAlbum[album.id];
            return (
              <li key={album.id} className="management-individual">
                <div className="management-individual-header">
                  <button
                    type="button"
                    className="management-individual-chevron"
                    onClick={() => toggleExpanded(album.id)}
                    aria-label={expanded ? `Collapse ${album.name}` : `Expand ${album.name}`}
                    aria-expanded={expanded}
                  >
                    {expanded ? "▾" : "▸"}
                  </button>
                  <span className="management-individual-name">
                    {album.name}{" "}
                    <span className="management-hint">
                      {album.photo_count.toLocaleString()} {album.photo_count === 1 ? "photo" : "photos"},{" "}
                      {album.manual_photo_count.toLocaleString()} added by hand
                    </span>
                  </span>
                  <span className="management-individual-actions">
                    <button type="button" onClick={() => onOpenAlbum(album.id)}>
                      Open album
                    </button>
                  </span>
                </div>

                {expanded && (
                  <div className="management-individual-faces">
                    {ids === undefined ? (
                      <p>Loading…</p>
                    ) : ids.length === 0 ? (
                      <p className="empty-state">No photos added by hand.</p>
                    ) : (
                      ids.map((photoId) => {
                        const photo = photoById.get(photoId);
                        return (
                          <div key={photoId} className="management-face">
                            <button
                              type="button"
                              className="management-face-image"
                              onClick={() => photo && onOpenPhoto(photo)}
                              title={photo?.filename ?? photoId}
                            >
                              <img src={thumbnailUrl(photoId, photo?.rotation)} alt={photo?.filename ?? ""} />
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
                      })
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
