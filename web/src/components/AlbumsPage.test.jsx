import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as client from "../api/client.js";
import AlbumsPage from "./AlbumsPage.jsx";

const ALBUMS = [
  { id: "a1", name: "Summer", photo_count: 5, manual_photo_count: 2 },
  { id: "a2", name: "Winter", photo_count: 0, manual_photo_count: 0 },
];
const PHOTOS = [
  { id: "1", filename: "beach.jpg" },
  { id: "2", filename: "sand.jpg" },
];

function setup(props = {}) {
  const handlers = {
    onBack: vi.fn(),
    onOpenPhoto: vi.fn(),
    onOpenAlbum: vi.fn(),
    onRemovePhotos: vi.fn().mockResolvedValue(),
  };
  render(<AlbumsPage albums={ALBUMS} photos={PHOTOS} {...handlers} {...props} />);
  return handlers;
}

describe("AlbumsPage", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(client, "fetchAlbumManualPhotoIds").mockResolvedValue(["1", "2"]);
  });

  it("lists albums with their counts and says so when there are none", () => {
    setup();
    expect(screen.getByText("Summer")).toBeInTheDocument();
    expect(screen.getByText(/5 photos, 2 added by hand/)).toBeInTheDocument();
    render(<AlbumsPage albums={[]} photos={[]} onBack={() => {}} onOpenPhoto={() => {}} onOpenAlbum={() => {}} />);
    expect(screen.getByText("No albums created yet.")).toBeInTheDocument();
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
});
