import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import FacesPage from "./FacesPage.jsx";
import * as client from "../api/client.js";

const ALICE = { id: "p1", name: "Alice", kind: "person", has_representative_thumbnail: false };
const REX = { id: "p2", name: "Rex", kind: "pet", has_representative_thumbnail: false };
const PHOTO = { id: "ph1", filename: "a.jpg", width: 10, height: 10 };
const FACES = [
  { id: "f1", photo_id: "ph1", tag_source: "auto", match_confidence: 0.81 },
  { id: "f2", photo_id: "ph1", tag_source: "manual", match_confidence: null },
];

function renderPage(props = {}) {
  return render(
    <FacesPage individuals={[ALICE, REX]} photos={[PHOTO]} onBack={() => {}} onOpenPhoto={() => {}} {...props} />
  );
}

describe("FacesPage", () => {
  beforeEach(() => {
    vi.spyOn(client, "fetchIndividualFaces").mockResolvedValue(FACES);
    vi.spyOn(client, "fetchUnmatchedPhotoIds").mockResolvedValue(["ph1", "gone"]);
  });
  afterEach(() => vi.restoreAllMocks());

  it("offers no way to create, rename, delete or group individuals", () => {
    renderPage();
    expect(screen.queryByPlaceholderText(/Add a person/)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Rename" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
    expect(screen.queryByText(/Groups/)).not.toBeInTheDocument();
  });

  it("lists an individual's faces and removes one", async () => {
    const untag = vi.spyOn(client, "untagFace").mockResolvedValue();
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Expand Alice" }));
    const removes = await screen.findAllByRole("button", { name: "Remove this tag from Alice" });
    expect(removes).toHaveLength(2);
    expect(screen.getByText(/auto - 81%/)).toBeInTheDocument();

    fireEvent.click(removes[0]);
    await waitFor(() => expect(untag).toHaveBeenCalledWith("f1"));
    await waitFor(() =>
      expect(screen.getAllByRole("button", { name: "Remove this tag from Alice" })).toHaveLength(1)
    );
  });

  it("shows a failed removal", async () => {
    vi.spyOn(client, "untagFace").mockRejectedValue(new Error("Editor access required"));
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Expand Alice" }));
    fireEvent.click((await screen.findAllByRole("button", { name: /Remove this tag/ }))[0]);
    expect(await screen.findByRole("alert")).toHaveTextContent("Editor access required");
  });

  it("adds faces by opening a photo that has unmatched faces", async () => {
    const onOpenPhoto = vi.fn();
    renderPage({ onOpenPhoto });
    fireEvent.click(screen.getByRole("button", { name: "Add faces to Alice" }));
    fireEvent.click(await screen.findByAltText("a.jpg"));
    expect(onOpenPhoto).toHaveBeenCalledWith(PHOTO);
  });

  it("does not offer unmatched-photo adding for a pet", () => {
    renderPage();
    expect(screen.queryByRole("button", { name: "Add faces to Rex" })).not.toBeInTheDocument();
  });

  it("re-fetches expanded individuals when reloadKey changes", async () => {
    const view = renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Expand Alice" }));
    await screen.findAllByRole("button", { name: /Remove this tag/ });
    expect(client.fetchIndividualFaces).toHaveBeenCalledTimes(1);
    view.rerender(
      <FacesPage individuals={[ALICE, REX]} photos={[PHOTO]} onBack={() => {}} onOpenPhoto={() => {}} reloadKey={1} />
    );
    await waitFor(() => expect(client.fetchIndividualFaces).toHaveBeenCalledTimes(2));
  });
});
