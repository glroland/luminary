import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
    fireEvent.click(await screen.findByRole("button", { name: /^Confirmed/ }));
    const removes = screen.getAllByRole("button", { name: "Remove this tag from Alice" });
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

  it("lists photos with unmatched faces newest first, undated last", async () => {
    const photos = [
      { id: "old", filename: "old.jpg", created_at: "2019-05-01T10:00:00+00:00" },
      { id: "undated", filename: "undated.jpg", created_at: null },
      { id: "new", filename: "new.jpg", created_at: "2024-05-01T10:00:00+00:00" },
    ];
    vi.spyOn(client, "fetchUnmatchedPhotoIds").mockResolvedValue(["old", "undated", "new"]);
    renderPage({ photos });
    fireEvent.click(screen.getByRole("button", { name: "Add faces to Alice" }));
    await screen.findByAltText("new.jpg");
    expect(screen.getAllByRole("img").map((img) => img.alt)).toEqual(["new.jpg", "old.jpg", "undated.jpg"]);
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

describe("FacesPage confirming", () => {
  const REVIEW = [
    { id: "high", photo_id: "ph1", tag_source: "auto", match_confidence: 0.9 },
    { id: "low", photo_id: "ph1", tag_source: "auto", match_confidence: 0.5 },
    { id: "mid", photo_id: "ph1", tag_source: "auto", match_confidence: 0.7 },
    { id: "done", photo_id: "ph1", tag_source: "manual", match_confidence: null },
  ];
  let confirm;

  beforeEach(() => {
    vi.spyOn(client, "fetchIndividualFaces").mockResolvedValue(REVIEW);
    confirm = vi.spyOn(client, "confirmFaces").mockImplementation(async (personId, ids) => ids);
  });
  afterEach(() => vi.restoreAllMocks());

  async function expand(props, { openConfirmed = true } = {}) {
    renderPage(props);
    fireEvent.click(screen.getByRole("button", { name: "Expand Alice" }));
    const toReview = await screen.findByRole("region", { name: "To review" });
    if (openConfirmed) fireEvent.click(screen.getByRole("button", { name: /^Confirmed/ }));
    return { toReview, confirmed: screen.getByRole("region", { name: "Confirmed" }) };
  }
  const boxes = () => screen.getAllByRole("checkbox", { name: "Select this face" });
  const images = (region) => within(region).getAllByTitle("Open the photo this face is in");
  const bulk = () => screen.getByRole("button", { name: /Confirm selected/ });

  it("starts with Confirmed collapsed and can collapse either subsection", async () => {
    const { toReview, confirmed } = await expand({}, { openConfirmed: false });
    const toggle = (name) => screen.getByRole("button", { name });
    expect(toggle(/^Confirmed/)).toHaveAttribute("aria-expanded", "false");
    expect(within(confirmed).queryByTitle("Open the photo this face is in")).not.toBeInTheDocument();
    expect(images(toReview)).toHaveLength(3);

    fireEvent.click(toggle(/^To review/));
    expect(within(toReview).queryByTitle("Open the photo this face is in")).not.toBeInTheDocument();
    fireEvent.click(toggle(/^Confirmed/));
    expect(images(confirmed)).toHaveLength(1);
  });

  it("confirms a face dropped on a collapsed Confirmed", async () => {
    const { toReview, confirmed } = await expand({}, { openConfirmed: false });
    fireEvent.dragStart(images(toReview)[0]);
    fireEvent.dragOver(confirmed);
    fireEvent.drop(confirmed);
    expect(confirm).toHaveBeenCalledWith("p1", ["high"]);
    await waitFor(() => expect(screen.getByRole("button", { name: "Confirmed (2)" })).toBeInTheDocument());
  });

  it("lists automatic matches in the order received, apart from confirmed ones", async () => {
    const { toReview, confirmed } = await expand();
    expect(within(toReview).getAllByText(/auto - /).map((el) => el.textContent)).toEqual([
      "auto - 90%",
      "auto - 50%",
      "auto - 70%",
    ]);
    expect(images(confirmed)).toHaveLength(1);
    expect(within(confirmed).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(within(confirmed).queryByRole("button", { name: /Confirm this/ })).not.toBeInTheDocument();
  });

  it("sorts To review by date either way or by confidence", async () => {
    const dated = { a: "2020-01-01", b: "2023-01-01", c: null };
    const photos = Object.entries(dated).map(([id, created_at]) => ({ id, filename: `${id}.jpg`, created_at }));
    // As the server sends them: newest first, undated last.
    client.fetchIndividualFaces.mockResolvedValue([
      { id: "newer", photo_id: "b", tag_source: "auto", match_confidence: 0.6 },
      { id: "older", photo_id: "a", tag_source: "auto", match_confidence: 0.5 },
      { id: "undated", photo_id: "c", tag_source: "auto", match_confidence: 0.9 },
    ]);
    const { toReview } = await expand({ photos });
    const scores = () => within(toReview).getAllByText(/auto - /).map((el) => el.textContent.slice(7));
    const sort = screen.getByRole("combobox", { name: "Sort by" });
    expect(sort).toHaveValue("date-desc");
    expect(scores()).toEqual(["60%", "50%", "90%"]);
    fireEvent.change(sort, { target: { value: "date-asc" } });
    expect(scores()).toEqual(["50%", "60%", "90%"]);
    fireEvent.change(sort, { target: { value: "confidence" } });
    expect(scores()).toEqual(["90%", "60%", "50%"]);
  });

  it("confirms one face and moves it to Confirmed", async () => {
    const { confirmed } = await expand();
    fireEvent.click(screen.getAllByRole("button", { name: "Confirm this is Alice" })[0]);
    expect(confirm).toHaveBeenCalledWith("p1", ["high"]);
    await waitFor(() => expect(images(confirmed)).toHaveLength(2));
    expect(screen.queryByText("auto - 90%")).not.toBeInTheDocument();
    expect(client.fetchIndividualFaces).toHaveBeenCalledTimes(1);
  });

  it("selects with checkboxes, Cmd-click and Shift-click, while a plain click opens the photo", async () => {
    const onOpenPhoto = vi.fn();
    const { toReview } = await expand({ onOpenPhoto });
    expect(bulk()).toBeDisabled();

    fireEvent.click(images(toReview)[0], { metaKey: true });
    expect(bulk()).toHaveTextContent("Confirm selected (1)");
    fireEvent.click(images(toReview)[2], { shiftKey: true });
    expect(bulk()).toHaveTextContent("Confirm selected (3)");
    fireEvent.click(images(toReview)[1], { ctrlKey: true });
    expect(bulk()).toHaveTextContent("Confirm selected (2)");
    fireEvent.click(boxes()[0]);
    expect(bulk()).toHaveTextContent("Confirm selected (1)");
    fireEvent.click(boxes()[0], { shiftKey: true });
    expect(onOpenPhoto).not.toHaveBeenCalled();

    fireEvent.click(images(toReview)[0]);
    expect(onOpenPhoto).toHaveBeenCalledWith(PHOTO);
    expect(confirm).not.toHaveBeenCalled();
  });

  it("extends a selection from a checkbox with Shift", async () => {
    await expand();
    fireEvent.click(boxes()[0]);
    fireEvent.click(boxes()[2], { shiftKey: true });
    expect(bulk()).toHaveTextContent("Confirm selected (3)");
  });

  it("selects all to review and confirms them in one request", async () => {
    const { confirmed } = await expand();
    fireEvent.click(screen.getByRole("button", { name: "Select all to review" }));
    fireEvent.click(bulk());
    expect(confirm).toHaveBeenCalledWith("p1", ["high", "low", "mid"]);
    await waitFor(() => expect(images(confirmed)).toHaveLength(4));
    expect(screen.getByText("Nothing to review.")).toBeInTheDocument();
  });

  it("confirms a face dragged onto Confirmed", async () => {
    const { toReview, confirmed } = await expand();
    fireEvent.dragStart(images(toReview)[1]);
    fireEvent.dragOver(confirmed);
    fireEvent.drop(confirmed);
    expect(confirm).toHaveBeenCalledWith("p1", ["low"]);
  });

  it("drags the whole selection, but only the dragged face if it is not selected", async () => {
    const { toReview, confirmed } = await expand();
    fireEvent.click(boxes()[0]);
    fireEvent.click(boxes()[1]);
    fireEvent.dragStart(images(toReview)[2]);
    fireEvent.drop(confirmed);
    expect(confirm).toHaveBeenLastCalledWith("p1", ["mid"]);
    await waitFor(() => expect(images(confirmed)).toHaveLength(2));

    fireEvent.dragStart(images(toReview)[0]);
    fireEvent.drop(confirmed);
    expect(confirm).toHaveBeenLastCalledWith("p1", ["high", "low"]);
  });

  it("ignores a drop that did not start on a face to review", async () => {
    const { toReview, confirmed } = await expand();
    fireEvent.drop(confirmed);
    fireEvent.dragStart(images(confirmed)[0]);
    fireEvent.drop(confirmed);
    fireEvent.dragStart(images(toReview)[0]);
    fireEvent.dragEnd(images(toReview)[0]);
    fireEvent.drop(confirmed);
    expect(confirm).not.toHaveBeenCalled();
  });

  it("shows a failure and reloads that person's faces", async () => {
    confirm.mockRejectedValue(new Error("Editor access required"));
    await expand();
    fireEvent.click(screen.getAllByRole("button", { name: "Confirm this is Alice" })[0]);
    expect(await screen.findByRole("alert")).toHaveTextContent("Editor access required");
    expect(client.fetchIndividualFaces).toHaveBeenCalledTimes(2);
    expect(client.fetchIndividualFaces).toHaveBeenLastCalledWith("p1");
  });

  it("reloads when the server skips a face that changed", async () => {
    confirm.mockResolvedValue([]);
    await expand();
    fireEvent.click(screen.getAllByRole("button", { name: "Confirm this is Alice" })[0]);
    await waitFor(() => expect(client.fetchIndividualFaces).toHaveBeenCalledTimes(2));
  });
});
