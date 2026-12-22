import { useEffect, useState } from "react";
import { createNote, deleteNote, fetchPhotoNotes, updateNote } from "../api/client.js";

// Few photos have notes, so there is no heading and no empty state: a photo
// without one shows only the "Add note" link (and nothing at all to someone
// who may not add one). The parent keys this on the photo id, so a draft
// never carries over to another photo.
export default function PhotoNotes({ photoId, onHasNotesChange }) {
  const [notes, setNotes] = useState([]);
  const [canAdd, setCanAdd] = useState(false);
  // null = no editor open; "new" = adding; otherwise the id being edited.
  const [editing, setEditing] = useState(null);
  const [draft, setDraft] = useState("");
  const [confirmingDelete, setConfirmingDelete] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    fetchPhotoNotes(photoId)
      .then((data) => {
        if (cancelled) return;
        setNotes(data.notes);
        setCanAdd(data.can_add);
      })
      // Most photos have no notes; a failed load isn't worth a message.
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [photoId]);

  function open(id, body = "") {
    setEditing(id);
    setDraft(body);
    setConfirmingDelete(null);
    setError(null);
  }

  async function run(action) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  function save(event) {
    event.preventDefault();
    run(async () => {
      if (editing === "new") {
        const note = await createNote(photoId, draft);
        setNotes((prev) => [...prev, note]);
        onHasNotesChange?.(photoId, true);
      } else {
        const note = await updateNote(editing, draft);
        setNotes((prev) => prev.map((existing) => (existing.id === note.id ? note : existing)));
      }
      setEditing(null);
    });
  }

  function remove(noteId) {
    run(async () => {
      await deleteNote(noteId);
      const remaining = notes.filter((note) => note.id !== noteId);
      setNotes(remaining);
      setConfirmingDelete(null);
      onHasNotesChange?.(photoId, remaining.length > 0);
    });
  }

  const editor = (
    <form className="photo-note-editor" onSubmit={save}>
      <textarea
        aria-label="Note"
        value={draft}
        maxLength={4000}
        rows={3}
        autoFocus
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.stopPropagation();
            setEditing(null);
          }
        }}
      />
      <div className="photo-note-actions">
        <button type="submit" disabled={busy || !draft.trim()}>
          Save
        </button>
        <button type="button" onClick={() => setEditing(null)}>
          Cancel
        </button>
      </div>
    </form>
  );

  if (!canAdd && notes.length === 0) return null;

  return (
    <div className="photo-notes">
      {notes.map((note) =>
        editing === note.id ? (
          <div key={note.id}>{editor}</div>
        ) : (
          <div key={note.id} className="photo-note">
            <p className="photo-note-body">{note.body}</p>
            <div className="photo-note-footer">
              <span>
                {note.author_name && `${note.author_name} · `}
                {new Date(note.created_at).toLocaleDateString()}
                {note.updated_at && " (edited)"}
              </span>
              {note.can_edit &&
                (confirmingDelete === note.id ? (
                  <span className="photo-note-actions">
                    <button type="button" disabled={busy} onClick={() => remove(note.id)}>
                      Confirm delete
                    </button>
                    <button type="button" onClick={() => setConfirmingDelete(null)}>
                      Keep
                    </button>
                  </span>
                ) : (
                  <span className="photo-note-actions">
                    <button type="button" onClick={() => open(note.id, note.body)}>
                      Edit
                    </button>
                    <button type="button" onClick={() => setConfirmingDelete(note.id)}>
                      Delete
                    </button>
                  </span>
                ))}
            </div>
          </div>
        )
      )}
      {editing === "new"
        ? editor
        : canAdd && (
            <button type="button" className="photo-note-add" onClick={() => open("new")}>
              + Add note
            </button>
          )}
      {error && (
        <p role="alert" className="photo-modal-tags-error">
          {error}
        </p>
      )}
    </div>
  );
}
