import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import AlbumHeader from "./AlbumHeader.jsx";

const ALBUM = {
  id: "a1",
  name: "Summer 2024",
  date_from: "2024-06-01",
  date_to: "2024-08-31",
  tag_match: "any",
  individual_match: "all",
  tag_ids: ["t1"],
  individual_ids: ["p1", "p2"],
  manual_photo_count: 3,
  photo_count: 42,
};
const TAGS = [
  { id: "t1", name: "Beach" },
  { id: "t2", name: "Pets" },
];
const PEOPLE = [
  { id: "p1", name: "Alice" },
  { id: "p2", name: "Bob" },
];

function setup(props = {}) {
  const onSave = vi.fn().mockResolvedValue();
  const onDelete = vi.fn().mockResolvedValue();
  render(<AlbumHeader album={ALBUM} tags={TAGS} individuals={PEOPLE} onSave={onSave} onDelete={onDelete} {...props} />);
  return { onSave, onDelete };
}

describe("AlbumHeader", () => {
  it("summarises what the album contains", () => {
    setup();
    expect(screen.getByRole("heading", { name: "Summer 2024" })).toBeInTheDocument();
    const summary = screen.getByText(/42 photos/);
    expect(summary).toHaveTextContent("3 added by hand");
    expect(summary).toHaveTextContent("any tag: Beach");
    expect(summary).toHaveTextContent("all of: Alice, Bob");
    expect(summary).toHaveTextContent("dates 2024-06-01 to 2024-08-31");
  });

  it("summarises excluded tags", () => {
    render(<AlbumHeader album={{ ...ALBUM, tag_ids: [], excluded_tag_ids: ["t2"] }} tags={TAGS} individuals={PEOPLE} />);
    expect(screen.getByText(/42 photos/)).toHaveTextContent("excluding tags: Pets");
  });

  it("names the parent and saves a new one, never offering a descendant", async () => {
    const albums = [
      { ...ALBUM, parent_id: "p" },
      { id: "p", name: "Family" },
      { id: "o", name: "Other" },
      { id: "c", name: "Child", parent_id: "a1" },
    ];
    const { onSave } = setup({ album: albums[0], albums });
    expect(screen.getByText(/42 photos/)).toHaveTextContent("inherits from Family");
    fireEvent.click(screen.getByRole("button", { name: "Edit album" }));
    const select = screen.getByLabelText("Inherit rules from");
    expect([...select.options].map((option) => option.value)).toEqual(["", "p", "o"]);
    fireEvent.change(select, { target: { value: "o" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ parent_id: "o" })));
  });

  it("is read-only without handlers", () => {
    render(<AlbumHeader album={ALBUM} tags={TAGS} individuals={PEOPLE} />);
    expect(screen.queryByRole("button", { name: "Edit album" })).not.toBeInTheDocument();
  });

  it("saves edits as a patch, clearing a blank date", async () => {
    const { onSave } = setup();
    fireEvent.click(screen.getByRole("button", { name: "Edit album" }));
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("Pets"), { target: { value: "exclude" } });
    fireEvent.change(screen.getAllByLabelText(/Match/)[0], { target: { value: "all" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({
        name: "Summer 2024",
        parent_id: null,
        date_from: "2024-06-01",
        date_to: null,
        tag_ids: ["t1"],
        excluded_tag_ids: ["t2"],
        tag_match: "all",
        individual_ids: ["p1", "p2"],
        excluded_individual_ids: [],
        individual_match: "all",
      })
    );
    await waitFor(() => expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument());
  });

  it("rejects an end date before the start date without saving", () => {
    const { onSave } = setup();
    fireEvent.click(screen.getByRole("button", { name: "Edit album" }));
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2024-01-01" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("alert")).toHaveTextContent(/end date/i);
    expect(onSave).not.toHaveBeenCalled();
  });

  it("keeps the panel open and shows the server's message on failure", async () => {
    setup({ onSave: vi.fn().mockRejectedValue(new Error("An album named 'x' already exists")) });
    fireEvent.click(screen.getByRole("button", { name: "Edit album" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already exists");
    expect(screen.getByRole("button", { name: "Save" })).toBeInTheDocument();
  });

  it("asks twice before deleting", async () => {
    const { onDelete } = setup();
    fireEvent.click(screen.getByRole("button", { name: "Edit album" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete album" }));
    expect(onDelete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Really delete this album?" }));
    await waitFor(() => expect(onDelete).toHaveBeenCalled());
  });
});
