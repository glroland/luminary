import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as client from "../api/client.js";
import AlbumsPage from "./AlbumsPage.jsx";

const ALBUMS = [
  { id: "a1", name: "Summer", photo_count: 5, manual_photo_count: 2, rotation_minutes: 15 },
  { id: "a2", name: "Winter", photo_count: 0, manual_photo_count: 0, rotation_minutes: 15 },
];

// Tests switch this to see the page as a non-admin.
let session = { isAdmin: true };
vi.mock("../auth.jsx", () => ({ useAuth: () => session }));
const PHOTOS = [
  { id: "1", filename: "beach.jpg" },
  { id: "2", filename: "sand.jpg" },
];

function setup(props = {}) {
  const handlers = {
    onBack: vi.fn(),
    onOpenPhoto: vi.fn(),
    onOpenAlbum: vi.fn(),
    onCreateAlbum: vi.fn().mockResolvedValue(),
    onRemovePhotos: vi.fn().mockResolvedValue(),
    onUpdateAlbum: vi.fn().mockResolvedValue(),
  };
  render(<AlbumsPage albums={ALBUMS} photos={PHOTOS} {...handlers} {...props} />);
  return handlers;
}

describe("AlbumsPage", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    session = { isAdmin: true };
    vi.spyOn(client, "fetchAlbumManualPhotoIds").mockResolvedValue(["1", "2"]);
    vi.spyOn(client, "fetchAlbumTokens").mockResolvedValue([
      {
        token: "default-token-1234567",
        label: null,
        created_at: "2025-12-31T00:00:00Z",
        last_used_at: null,
        is_default: true,
      },
      { token: "kitchen-token-123456", label: "kitchen", created_at: "2026-01-01T00:00:00Z", last_used_at: null },
    ]);
  });

  it("lists albums with their counts and says so when there are none", () => {
    setup();
    expect(screen.getByText("Summer")).toBeInTheDocument();
    expect(screen.getByText(/5 photos, 2 added by hand/)).toBeInTheDocument();
    render(<AlbumsPage albums={[]} photos={[]} onBack={() => {}} onOpenPhoto={() => {}} onOpenAlbum={() => {}} />);
    expect(screen.getByText(/No albums yet\. Create one above/)).toBeInTheDocument();
  });

  it("adds an included or excluded tag, and removes one", async () => {
    const tags = [
      { id: "t1", name: "Beach" },
      { id: "t2", name: "Blurry" },
      { id: "t3", name: "Pets" },
    ];
    const albums = [{ ...ALBUMS[0], tag_ids: ["t1"], excluded_tag_ids: [] }];
    const { onUpdateAlbum } = setup({ albums, tags });
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    // Only tags not already used are offered.
    const picker = screen.getByLabelText("Tag to add to Summer");
    expect([...picker.options].map((o) => o.textContent)).toEqual(["Choose a tag…", "Blurry", "Pets"]);
    fireEvent.change(picker, { target: { value: "t2" } });
    fireEvent.change(screen.getByLabelText("Include or exclude tag for Summer"), { target: { value: "exclude" } });
    fireEvent.click(screen.getByRole("button", { name: "Add tag to Summer" }));
    await waitFor(() =>
      expect(onUpdateAlbum).toHaveBeenCalledWith("a1", { tag_ids: ["t1"], excluded_tag_ids: ["t2"] })
    );
    fireEvent.click(screen.getByRole("button", { name: "Remove tag Beach from Summer" }));
    await waitFor(() => expect(onUpdateAlbum).toHaveBeenLastCalledWith("a1", { tag_ids: [], excluded_tag_ids: [] }));
  });

  it("shows exclusions as removable chips", async () => {
    const tags = [{ id: "t2", name: "Blurry" }];
    const albums = [{ ...ALBUMS[0], tag_ids: [], excluded_tag_ids: ["t2"] }];
    const { onUpdateAlbum } = setup({ albums, tags });
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    expect(screen.getByText(/not Blurry/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Remove exclusion Blurry from Summer" }));
    await waitFor(() => expect(onUpdateAlbum).toHaveBeenCalledWith("a1", { tag_ids: [], excluded_tag_ids: [] }));
  });

  it("adds an excluded individual, and removes an included one", async () => {
    const individuals = [
      { id: "p1", name: "Alice" },
      { id: "p2", name: "Bob" },
    ];
    const albums = [{ ...ALBUMS[0], individual_ids: ["p1"], excluded_individual_ids: [] }];
    const { onUpdateAlbum } = setup({ albums, individuals });
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    const picker = screen.getByLabelText("Individual to add to Summer");
    expect([...picker.options].map((o) => o.textContent)).toEqual(["Choose an individual…", "Bob"]);
    fireEvent.change(picker, { target: { value: "p2" } });
    fireEvent.change(screen.getByLabelText("Include or exclude individual for Summer"), {
      target: { value: "exclude" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Add individual to Summer" }));
    await waitFor(() =>
      expect(onUpdateAlbum).toHaveBeenCalledWith("a1", { individual_ids: ["p1"], excluded_individual_ids: ["p2"] })
    );
    fireEvent.click(screen.getByRole("button", { name: "Remove individual Alice from Summer" }));
    await waitFor(() =>
      expect(onUpdateAlbum).toHaveBeenLastCalledWith("a1", { individual_ids: [], excluded_individual_ids: [] })
    );
  });

  it("shows the help text only once there is an album", () => {
    const { unmount } = render(
      <AlbumsPage albums={[]} photos={[]} onBack={() => {}} onOpenPhoto={() => {}} onOpenAlbum={() => {}} />,
    );
    expect(screen.queryByText(/Expand an album to set its slideshow options/)).not.toBeInTheDocument();
    unmount();
    setup();
    expect(screen.getByText(/Expand an album to set its slideshow options/)).toBeInTheDocument();
  });

  it("sets an album's parent", async () => {
    const { onUpdateAlbum } = setup();
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    fireEvent.change(screen.getByLabelText("Parent album of Summer"), { target: { value: "a2" } });
    await waitFor(() => expect(onUpdateAlbum).toHaveBeenCalledWith("a1", { parent_id: "a2" }));
  });

  it("sets and clears the default album", async () => {
    const albums = [{ ...ALBUMS[0], is_default: true }, ALBUMS[1]];
    const handlers = setup({ albums });
    expect(screen.getByText("default")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Set Winter as default" }));
    await waitFor(() => expect(handlers.onUpdateAlbum).toHaveBeenCalledWith("a2", { is_default: true }));
    fireEvent.click(screen.getByRole("button", { name: "Remove Summer as default" }));
    await waitFor(() => expect(handlers.onUpdateAlbum).toHaveBeenCalledWith("a1", { is_default: false }));
  });

  it("creates an album by name", async () => {
    const handlers = setup();
    const button = screen.getByRole("button", { name: "Create album" });
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByLabelText("New album name"), { target: { value: "  Beach  " } });
    fireEvent.click(button);
    await waitFor(() => expect(handlers.onCreateAlbum).toHaveBeenCalledWith("Beach"));
    await waitFor(() => expect(screen.getByLabelText("New album name")).toHaveValue(""));
  });

  it("shows why creating an album failed", async () => {
    setup({ onCreateAlbum: vi.fn().mockRejectedValue(new Error("Album name already exists")) });
    fireEvent.change(screen.getByLabelText("New album name"), { target: { value: "Summer" } });
    fireEvent.click(screen.getByRole("button", { name: "Create album" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Album name already exists");
    expect(screen.getByLabelText("New album name")).toHaveValue("Summer");
  });

  it("lazily loads an album's hand-added photos when expanded", async () => {
    setup();
    expect(client.fetchAlbumManualPhotoIds).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    expect(await screen.findByAltText("beach.jpg")).toBeInTheDocument();
    expect(client.fetchAlbumManualPhotoIds).toHaveBeenCalledWith("a1");
  });

  it("removes a photo from the album with the ×", async () => {
    const { onRemovePhotos } = setup();
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    await screen.findByAltText("beach.jpg");
    fireEvent.click(screen.getByRole("button", { name: "Remove beach.jpg from Summer" }));
    await waitFor(() => expect(onRemovePhotos).toHaveBeenCalledWith("a1", ["1"]));
    await waitFor(() => expect(screen.queryByAltText("beach.jpg")).not.toBeInTheDocument());
    expect(screen.getByAltText("sand.jpg")).toBeInTheDocument();
  });

  it("keeps the photo and shows the message when removal fails", async () => {
    setup({ onRemovePhotos: vi.fn().mockRejectedValue(new Error("nope")) });
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    await screen.findByAltText("beach.jpg");
    fireEvent.click(screen.getByRole("button", { name: "Remove beach.jpg from Summer" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("nope");
    expect(screen.getByAltText("beach.jpg")).toBeInTheDocument();
  });

  it("opens an album in the gallery and a photo in the viewer", async () => {
    const { onOpenAlbum, onOpenPhoto } = setup();
    fireEvent.click(screen.getAllByRole("button", { name: "Open album" })[0]);
    expect(onOpenAlbum).toHaveBeenCalledWith("a1");
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    fireEvent.click(await screen.findByAltText("beach.jpg"));
    expect(onOpenPhoto).toHaveBeenCalledWith(PHOTOS[0]);
  });

  it("changes the slideshow interval on blur, and ignores an invalid value", async () => {
    const { onUpdateAlbum } = setup();
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    const input = await screen.findByLabelText("Minutes to show each image from Summer");
    expect(input).toHaveValue(15);
    fireEvent.change(input, { target: { value: "30" } });
    fireEvent.blur(input);
    await waitFor(() => expect(onUpdateAlbum).toHaveBeenCalledWith("a1", { rotation_minutes: 30 }));
    fireEvent.change(input, { target: { value: "0" } });
    fireEvent.blur(input);
    expect(onUpdateAlbum).toHaveBeenCalledTimes(1);
    expect(input).toHaveValue(15);
  });

  it("lists tokens and adds one that starts out random but editable", async () => {
    vi.spyOn(client, "createAlbumToken").mockImplementation(async (_id, body) => ({
      ...body,
      created_at: "2026-01-02T00:00:00Z",
      last_used_at: null,
    }));
    setup();
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    expect(await screen.findByText("kitchen-token-123456")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Add token" }));
    const field = screen.getByLabelText("Token");
    expect(field.value).toMatch(/^[A-Za-z0-9_-]{32}$/);
    fireEvent.change(field, { target: { value: "my-own-token-1234567" } });
    fireEvent.change(screen.getByLabelText("Token label"), { target: { value: "den" } });
    fireEvent.click(screen.getByRole("button", { name: "Create token" }));
    expect(await screen.findByText("my-own-token-1234567")).toBeInTheDocument();
    expect(client.createAlbumToken).toHaveBeenCalledWith("a1", { token: "my-own-token-1234567", label: "den" });
  });

  it("edits and deletes a token, showing the server's message on failure", async () => {
    vi.spyOn(client, "updateAlbumToken").mockRejectedValueOnce(new Error("That token is already in use"));
    vi.spyOn(client, "deleteAlbumToken").mockResolvedValue();
    setup();
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    await screen.findByText("kitchen-token-123456");
    fireEvent.click(screen.getByRole("button", { name: "Edit token kitchen-token-123456" }));
    fireEvent.change(screen.getByLabelText("Token"), { target: { value: "taken-token-1234567" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already in use");
    expect(client.updateAlbumToken).toHaveBeenCalledWith("a1", "kitchen-token-123456", {
      token: "taken-token-1234567",
      label: "kitchen",
    });
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete token kitchen-token-123456" }));
    await waitFor(() => expect(screen.queryByText("kitchen-token-123456")).not.toBeInTheDocument());
    expect(client.deleteAlbumToken).toHaveBeenCalledWith("a1", "kitchen-token-123456");
  });

  it("links each token to the full-screen display in a new tab, via the URL fragment", async () => {
    const writeText = vi.fn().mockResolvedValue();
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    setup();
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    const link = await screen.findByRole("link", { name: "Open display for token default-token-1234567" });
    expect(link).toHaveAttribute("href", `${window.location.origin}/display#token=default-token-1234567`);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
    expect(link.getAttribute("href")).not.toContain("?"); // fragment, never a query string
    fireEvent.click(screen.getByRole("button", { name: "Copy link for token default-token-1234567" }));
    expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/display#token=default-token-1234567`);
  });

  it("can regenerate the default token but not delete it", async () => {
    vi.spyOn(client, "updateAlbumToken").mockImplementation(async (_id, _token, patch) => ({
      token: patch.token,
      label: null,
      created_at: "2025-12-31T00:00:00Z",
      last_used_at: null,
      is_default: true,
    }));
    setup();
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    await screen.findByText("default-token-1234567");
    expect(screen.queryByRole("button", { name: "Delete token default-token-1234567" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Regenerate token default-token-1234567" }));
    await waitFor(() => expect(screen.queryByText("default-token-1234567")).not.toBeInTheDocument());
    const [, , patch] = client.updateAlbumToken.mock.calls[0];
    expect(patch.token).toMatch(/^[A-Za-z0-9_-]{32}$/);
    expect(await screen.findByText(patch.token)).toBeInTheDocument();
  });

  it("hides the tokens from a non-admin", async () => {
    session = { isAdmin: false };
    setup();
    fireEvent.click(screen.getByRole("button", { name: "Expand Summer" }));
    await screen.findByAltText("beach.jpg");
    expect(screen.queryByText("Remote access")).not.toBeInTheDocument();
    expect(client.fetchAlbumTokens).not.toHaveBeenCalled();
  });

  it("orders sub-albums under their parents, alphabetically, and names the parent", () => {
    const album = (id, name, parent_id = null) => ({ ...ALBUMS[0], id, name, parent_id });
    setup({
      albums: [
        album("1", "Zoo"),
        album("2", "beach", "4"),
        album("3", "Dunes", "2"),
        album("4", "Trips"),
        album("5", "Alps", "4"),
        album("6", "Animals"),
      ],
    });
    const names = screen.getAllByRole("button", { name: /^Expand / }).map((b) => b.getAttribute("aria-label").slice(7));
    expect(names).toEqual(["Animals", "Trips", "Alps", "beach", "Dunes", "Zoo"]);
    expect(screen.getByText("Inherits from beach")).toBeInTheDocument();
    expect(screen.getAllByText("Inherits from Trips")).toHaveLength(2);
  });
});
