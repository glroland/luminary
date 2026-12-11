import { act, fireEvent, render, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as client from "../api/client.js";
import PhotoModal from "./PhotoModal.jsx";

vi.mock("./PhotoMap.jsx", () => ({ default: () => <div data-testid="photo-map" /> }));
vi.mock("../api/client.js", async (importOriginal) => ({
  ...(await importOriginal()),
  fetchBackendStatus: vi.fn(),
  fetchFaces: vi.fn(),
  fetchIndividuals: vi.fn(),
  tagFace: vi.fn(),
  untagFace: vi.fn(),
  fetchPhotoTags: vi.fn(),
  fetchTags: vi.fn(),
}));

let session = { isAdmin: false, isEditor: true };
vi.mock("../auth.jsx", () => ({ useAuth: () => session }));

const PHOTO = { id: "1", filename: "beach.jpg", width: 1000, height: 800, created_at: "2024-01-01T00:00:00Z" };
const ALICE = { id: "person-1", name: "Alice", kind: "person", has_representative_thumbnail: false };

function measureImage() {
  const img = document.querySelector(".photo-modal-image-pane img");
  for (const [key, value] of Object.entries({ offsetLeft: 0, offsetTop: 0, offsetWidth: 1000, offsetHeight: 800 })) {
    Object.defineProperty(img, key, { value, configurable: true });
  }
  Object.defineProperty(img, "naturalWidth", { value: 1000, configurable: true });
  Object.defineProperty(img, "naturalHeight", { value: 800, configurable: true });
  fireEvent.load(img);
}

async function waitForElement(selector) {
  await waitFor(() => expect(document.querySelector(selector)).toBeInTheDocument());
  return document.querySelector(selector);
}

describe("PhotoModal face tagging for an editor", () => {
  beforeEach(() => {
    session = { isAdmin: false, isEditor: true };
    client.fetchBackendStatus.mockResolvedValue({ status: "ready", message: "", steps: [], error: null });
    client.fetchIndividuals.mockResolvedValue([ALICE]);
    client.fetchPhotoTags.mockResolvedValue([]);
    client.fetchTags.mockResolvedValue([]);
  });
  afterEach(() => vi.clearAllMocks());

  it("tags a face with f + right-click, but shows no add-person or tag controls", async () => {
    client.fetchFaces.mockResolvedValue([{ id: "face-1", x1: 100, y1: 100, x2: 300, y2: 300, person_id: null }]);
    client.tagFace.mockResolvedValue({ id: "face-1", person_id: "person-1" });
    render(<PhotoModal photo={PHOTO} onClose={() => {}} />);
    measureImage();
    fireEvent.keyDown(window, { key: "f" });

    const box = await waitForElement(".photo-modal-bbox-face");
    fireEvent.mouseDown(box, { button: 2, clientX: 50, clientY: 60 });
    const menu = await waitForElement(".face-tag-menu");
    fireEvent.mouseEnter(within(menu).getByText("Alice"));
    fireEvent.mouseUp(window, { button: 2 });

    await waitFor(() => expect(client.tagFace).toHaveBeenCalledWith("face-1", "person-1"));
    expect(document.querySelector(".photo-modal-add-person")).toBeNull();
    expect(document.querySelector(".photo-modal-add-tag")).toBeNull();
  });

  it("unmatches an auto-matched face", async () => {
    client.fetchFaces.mockResolvedValue([
      { id: "face-1", x1: 100, y1: 100, x2: 300, y2: 300, person_id: "person-1", tag_source: "auto" },
    ]);
    client.untagFace.mockResolvedValue();
    render(<PhotoModal photo={PHOTO} onClose={() => {}} />);
    measureImage();
    fireEvent.keyDown(window, { key: "f" });

    const box = await waitForElement(".photo-modal-bbox-face");
    fireEvent.mouseDown(box, { button: 2, clientX: 50, clientY: 60 });
    const menu = await waitForElement(".face-tag-menu");
    fireEvent.mouseEnter(within(menu).getByText("Unmatch"));
    fireEvent.mouseUp(window, { button: 2 });

    await waitFor(() => expect(client.untagFace).toHaveBeenCalledWith("face-1"));
    await waitFor(() => expect(document.querySelector(".photo-modal-bbox-face-tagged")).toBeNull());
  });

  it("tells a guest to sign in instead of opening the tag menu", async () => {
    session = { isAdmin: false, isEditor: false };
    client.fetchFaces.mockResolvedValue([{ id: "face-1", x1: 100, y1: 100, x2: 300, y2: 300, person_id: null }]);
    render(<PhotoModal photo={PHOTO} onClose={() => {}} />);
    measureImage();
    fireEvent.keyDown(window, { key: "f" });
    const box = await waitForElement(".photo-modal-bbox-face");
    fireEvent.mouseDown(box, { button: 2, clientX: 50, clientY: 60 });
    await act(async () => {});
    expect(document.querySelector(".face-tag-menu-item")).toHaveTextContent("Sign in for face matching");
    expect(client.tagFace).not.toHaveBeenCalled();
  });
});
