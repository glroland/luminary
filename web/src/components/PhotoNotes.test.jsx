import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import PhotoNotes from "./PhotoNotes.jsx";
import { createNote, deleteNote, fetchPhotoNotes } from "../api/client.js";

vi.mock("../api/client.js", () => ({
  createNote: vi.fn(),
  deleteNote: vi.fn(),
  fetchPhotoNotes: vi.fn(),
  updateNote: vi.fn(),
}));

const note = { id: "n1", author_name: "Ann", body: "Last hike", created_at: "2026-12-21T12:00:00Z", can_edit: false };

describe("PhotoNotes", () => {
  beforeEach(() => vi.resetAllMocks());

  it("shows nothing for a photo with no notes to someone who cannot add one", async () => {
    fetchPhotoNotes.mockResolvedValue({ notes: [], can_add: false });
    const { container } = render(<PhotoNotes photoId="p1" />);
    await waitFor(() => expect(fetchPhotoNotes).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it("offers no edit controls on someone else's note", async () => {
    fetchPhotoNotes.mockResolvedValue({ notes: [note], can_add: true });
    render(<PhotoNotes photoId="p1" />);
    expect(await screen.findByText("Last hike")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
  });

  it("adds a note and deletes it after confirming", async () => {
    const onHasNotesChange = vi.fn();
    fetchPhotoNotes.mockResolvedValue({ notes: [], can_add: true });
    createNote.mockResolvedValue({ ...note, can_edit: true });
    deleteNote.mockResolvedValue();
    render(<PhotoNotes photoId="p1" onHasNotesChange={onHasNotesChange} />);

    fireEvent.click(await screen.findByRole("button", { name: "+ Add note" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Note" }), { target: { value: "Last hike" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(createNote).toHaveBeenCalledWith("p1", "Last hike");
    await waitFor(() => expect(onHasNotesChange).toHaveBeenLastCalledWith("p1", true));

    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: "Confirm delete" }));
    expect(deleteNote).toHaveBeenCalledWith("n1");
    await waitFor(() => expect(onHasNotesChange).toHaveBeenLastCalledWith("p1", false));
  });
});
