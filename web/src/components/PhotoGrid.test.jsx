import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as client from "../api/client.js";
import PhotoGrid, { BATCH_SIZE } from "./PhotoGrid.jsx";

vi.mock("../api/client.js", async (importOriginal) => ({
  ...(await importOriginal()),
  fetchTags: vi.fn(),
  fetchPhotoTags: vi.fn(),
  tagPhoto: vi.fn(),
  untagPhoto: vi.fn(),
}));

const PHOTOS = [
  { id: "1", filename: "beach.jpg" },
  { id: "2", filename: "mountain.jpg" },
];

function rightClick(element) {
  fireEvent.contextMenu(element, { clientX: 50, clientY: 60 });
}

describe("PhotoGrid", () => {
  beforeEach(() => {
    client.fetchTags.mockResolvedValue([
      { id: "tag-1", name: "Vacation" },
      { id: "tag-2", name: "Pets" },
    ]);
    client.fetchPhotoTags.mockResolvedValue([]);
    client.tagPhoto.mockResolvedValue();
    client.untagPhoto.mockResolvedValue();
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  describe("multi-selection", () => {
    const THREE = [
      { id: "1", filename: "a.jpg" },
      { id: "2", filename: "b.jpg" },
      { id: "3", filename: "c.jpg" },
    ];
    const card = (name) => screen.getByAltText(name).closest(".photo-card");
    const selectedNames = () =>
      Array.from(document.querySelectorAll(".photo-card-selected img")).map((img) => img.alt);

    it("ctrl-click toggles photos without opening them", () => {
      const onSelect = vi.fn();
      render(<PhotoGrid photos={THREE} onSelect={onSelect} />);
      fireEvent.click(screen.getByAltText("a.jpg"), { ctrlKey: true });
      fireEvent.click(screen.getByAltText("c.jpg"), { metaKey: true });
      expect(selectedNames()).toEqual(["a.jpg", "c.jpg"]);
      fireEvent.click(screen.getByAltText("a.jpg"), { ctrlKey: true });
      expect(selectedNames()).toEqual(["c.jpg"]);
      expect(onSelect).not.toHaveBeenCalled();
    });

    it("shift-click selects a range, and a plain click clears it and opens the photo", () => {
      const onSelect = vi.fn();
      render(<PhotoGrid photos={THREE} onSelect={onSelect} />);
      fireEvent.click(screen.getByAltText("a.jpg"), { ctrlKey: true });
      fireEvent.click(screen.getByAltText("c.jpg"), { shiftKey: true });
      expect(selectedNames()).toEqual(["a.jpg", "b.jpg", "c.jpg"]);
      fireEvent.click(screen.getByAltText("b.jpg"));
      expect(selectedNames()).toEqual([]);
      expect(onSelect).toHaveBeenCalledTimes(1);
    });

    it("moves and extends the selection with the arrow keys, Escape clears it", () => {
      render(<PhotoGrid photos={THREE} onSelect={() => {}} />);
      fireEvent.click(screen.getByAltText("a.jpg"), { ctrlKey: true });
      fireEvent.keyDown(window, { key: "ArrowRight", shiftKey: true });
      fireEvent.keyDown(window, { key: "ArrowRight", shiftKey: true });
      expect(selectedNames()).toEqual(["a.jpg", "b.jpg", "c.jpg"]);
      fireEvent.keyDown(window, { key: "ArrowLeft" });
      expect(selectedNames()).toEqual(["b.jpg"]);
      fireEvent.keyDown(window, { key: "Escape" });
      expect(selectedNames()).toEqual([]);
    });

    it("ignores the arrow keys when keysEnabled is false", () => {
      const { rerender } = render(<PhotoGrid photos={THREE} onSelect={() => {}} />);
      fireEvent.click(screen.getByAltText("a.jpg"), { ctrlKey: true });
      rerender(<PhotoGrid photos={THREE} onSelect={() => {}} keysEnabled={false} />);
      fireEvent.keyDown(window, { key: "ArrowRight" });
      expect(selectedNames()).toEqual(["a.jpg"]);
    });

    it("tags every selected photo, and untags them all once they all share the tag", async () => {
      client.fetchPhotoTags.mockImplementation(async (id) =>
        id === "1" ? [{ id: "tag-1", name: "Vacation" }] : []
      );
      render(<PhotoGrid photos={THREE} onSelect={() => {}} />);
      fireEvent.click(screen.getByAltText("a.jpg"), { ctrlKey: true });
      fireEvent.click(screen.getByAltText("b.jpg"), { ctrlKey: true });
      rightClick(card("b.jpg"));
      expect(await screen.findByText("2 photos selected")).toBeInTheDocument();

      // Only one of the two has it: partial, so clicking adds it to the other.
      const vacation = await screen.findByText("Vacation");
      await waitFor(() => expect(vacation.closest("[aria-checked]")).toHaveAttribute("aria-checked", "mixed"));
      fireEvent.click(vacation);
      await waitFor(() => expect(client.tagPhoto).toHaveBeenCalledTimes(1));
      expect(client.tagPhoto).toHaveBeenCalledWith("2", "tag-1");
      await waitFor(() => expect(vacation.closest("[aria-checked]")).toHaveAttribute("aria-checked", "true"));

      // Now both have it: clicking removes it from both.
      fireEvent.click(vacation);
      await waitFor(() => expect(client.untagPhoto).toHaveBeenCalledTimes(2));
      expect(client.untagPhoto).toHaveBeenCalledWith("1", "tag-1");
      expect(client.untagPhoto).toHaveBeenCalledWith("2", "tag-1");
    });

    it("right-clicking an unselected photo acts on just that photo", async () => {
      render(<PhotoGrid photos={THREE} onSelect={() => {}} />);
      fireEvent.click(screen.getByAltText("a.jpg"), { ctrlKey: true });
      rightClick(card("c.jpg"));
      fireEvent.click(await screen.findByText("Vacation"));
      await waitFor(() => expect(client.tagPhoto).toHaveBeenCalledWith("3", "tag-1"));
      expect(client.tagPhoto).toHaveBeenCalledTimes(1);
      expect(selectedNames()).toEqual([]);
    });
  });

  describe("album actions in the right-click menu", () => {
    const ALBUMS = [
      { id: "a1", name: "Summer" },
      { id: "a2", name: "Winter" },
    ];

    it("offers no album entries without a handler", async () => {
      render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} albums={ALBUMS} />);
      rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));
      await screen.findByText("Vacation");
      expect(screen.queryByText(/add to album/i)).not.toBeInTheDocument();
    });

    it("adds a whole selection to a chosen album", async () => {
      const onAddToAlbum = vi.fn().mockResolvedValue();
      render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} albums={ALBUMS} onAddToAlbum={onAddToAlbum} />);
      fireEvent.click(screen.getByAltText("beach.jpg"), { ctrlKey: true });
      fireEvent.click(screen.getByAltText("mountain.jpg"), { ctrlKey: true });
      rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));

      fireEvent.click(await screen.findByText(/add to album/i));
      fireEvent.click(screen.getByText("Winter"));

      await waitFor(() => expect(onAddToAlbum).toHaveBeenCalledWith("a2", ["1", "2"]));
      await waitFor(() => expect(document.querySelector(".tag-menu")).not.toBeInTheDocument());
    });

    it("creates a new album with the photos", async () => {
      const onCreateAlbumWith = vi.fn().mockResolvedValue();
      render(
        <PhotoGrid
          photos={PHOTOS}
          onSelect={() => {}}
          albums={ALBUMS}
          onAddToAlbum={vi.fn()}
          onCreateAlbumWith={onCreateAlbumWith}
        />
      );
      rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));
      fireEvent.click(await screen.findByText(/add to album/i));
      const input = screen.getByLabelText("New album name");
      fireEvent.change(input, { target: { value: "Fresh" } });
      fireEvent.submit(input.closest("form"));
      await waitFor(() => expect(onCreateAlbumWith).toHaveBeenCalledWith("Fresh", ["1"]));
    });

    it("inside an album, doesn't offer that album to add to, and has no remove item", async () => {
      render(
        <PhotoGrid
          photos={PHOTOS}
          onSelect={() => {}}
          albums={ALBUMS}
          currentAlbumId="a1"
          onAddToAlbum={vi.fn()}
        />
      );
      rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));
      fireEvent.click(await screen.findByText(/add to album/i));
      expect(screen.queryByText("Summer")).not.toBeInTheDocument();
      expect(screen.queryByText(/remove from this album/i)).not.toBeInTheDocument();
    });

    it("shows a failure's message and keeps the menu open", async () => {
      const onAddToAlbum = vi.fn().mockRejectedValue(new Error("boom"));
      render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} albums={ALBUMS} onAddToAlbum={onAddToAlbum} />);
      rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));
      fireEvent.click(await screen.findByText(/add to album/i));
      fireEvent.click(screen.getByText("Summer"));
      expect(await screen.findByText("boom")).toBeInTheDocument();
    });
  });

  describe("trip actions in the right-click menu", () => {
    const TRIPS = [
      { id: "t1", name: "Italy, May 2019" },
      { id: "t2", name: "Florida, Dec 2019" },
    ];

    it("offers no trip entries without trips or handlers", async () => {
      render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} />);
      rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));
      await screen.findByText("Vacation");
      expect(screen.queryByText(/add to trip/i)).not.toBeInTheDocument();
      expect(screen.queryByText(/remove from this trip/i)).not.toBeInTheDocument();
    });

    it("adds the right-clicked photo to a chosen trip", async () => {
      const onAddToTrip = vi.fn().mockResolvedValue();
      render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} trips={TRIPS} onAddToTrip={onAddToTrip} />);
      rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));

      fireEvent.click(await screen.findByText(/add to trip/i));
      fireEvent.click(screen.getByText("Florida, Dec 2019"));

      await waitFor(() => expect(onAddToTrip).toHaveBeenCalledWith("t2", ["1"]));
      await waitFor(() => expect(document.querySelector(".tag-menu")).not.toBeInTheDocument());
    });

    it("adds a whole selection at once", async () => {
      const onAddToTrip = vi.fn().mockResolvedValue();
      render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} trips={TRIPS} onAddToTrip={onAddToTrip} />);
      fireEvent.click(screen.getByAltText("beach.jpg"), { ctrlKey: true });
      fireEvent.click(screen.getByAltText("mountain.jpg"), { ctrlKey: true });
      rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));

      fireEvent.click(await screen.findByText(/add to trip/i));
      fireEvent.click(screen.getByText("Italy, May 2019"));

      await waitFor(() => expect(onAddToTrip).toHaveBeenCalledWith("t1", ["1", "2"]));
    });

    it("inside a trip, removes photos from it and sets a cover, and doesn't offer that trip to add to", async () => {
      const onRemoveFromTrip = vi.fn().mockResolvedValue();
      const onSetTripCover = vi.fn().mockResolvedValue();
      render(
        <PhotoGrid
          photos={PHOTOS}
          onSelect={() => {}}
          trips={TRIPS}
          currentTripId="t1"
          onAddToTrip={vi.fn()}
          onRemoveFromTrip={onRemoveFromTrip}
          onSetTripCover={onSetTripCover}
        />,
      );
      rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));

      fireEvent.click(await screen.findByText(/use as the trip.s cover/i));
      await waitFor(() => expect(onSetTripCover).toHaveBeenCalledWith("1"));

      rightClick(screen.getByAltText("mountain.jpg").closest(".photo-card"));
      fireEvent.click(await screen.findByText(/add to trip/i));
      expect(screen.queryByText("Italy, May 2019")).not.toBeInTheDocument();
      expect(screen.getByText("Florida, Dec 2019")).toBeInTheDocument();

      rightClick(screen.getByAltText("mountain.jpg").closest(".photo-card"));
      fireEvent.click(await screen.findByText(/remove from this trip/i));
      await waitFor(() => expect(onRemoveFromTrip).toHaveBeenCalledWith(["2"]));
    });

    it("only offers a cover for a single photo", async () => {
      render(
        <PhotoGrid photos={PHOTOS} onSelect={() => {}} currentTripId="t1" onRemoveFromTrip={vi.fn()} onSetTripCover={vi.fn()} />,
      );
      fireEvent.click(screen.getByAltText("beach.jpg"), { ctrlKey: true });
      fireEvent.click(screen.getByAltText("mountain.jpg"), { ctrlKey: true });
      rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));
      await screen.findByText(/remove from this trip/i);
      expect(screen.queryByText(/use as the trip.s cover/i)).not.toBeInTheDocument();
    });

    it("shows why an action failed and leaves the menu open", async () => {
      const onAddToTrip = vi.fn().mockRejectedValue(new Error("Trip or home not found"));
      render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} trips={TRIPS} onAddToTrip={onAddToTrip} />);
      rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));

      fireEvent.click(await screen.findByText(/add to trip/i));
      fireEvent.click(screen.getByText("Italy, May 2019"));

      expect(await screen.findByText("Trip or home not found")).toBeInTheDocument();
      expect(document.querySelector(".tag-menu")).toBeInTheDocument();
    });
  });

  it("shows the empty message when there are no photos", () => {
    render(<PhotoGrid photos={[]} onSelect={() => {}} emptyMessage="Nothing here." />);
    expect(screen.getByText("Nothing here.")).toBeInTheDocument();
  });

  it("selects a photo when its thumbnail is clicked", () => {
    const onSelect = vi.fn();
    render(<PhotoGrid photos={PHOTOS} onSelect={onSelect} />);

    fireEvent.click(screen.getByAltText("beach.jpg"));

    // Second argument: the clicked tile's centre, for the modal's open animation.
    expect(onSelect).toHaveBeenCalledWith(PHOTOS[0], { x: expect.any(Number), y: expect.any(Number) });
  });

  it("opens a tag menu on right-click, fetching the catalog and the photo's current tags", async () => {
    client.fetchPhotoTags.mockResolvedValue([{ id: "tag-1", name: "Vacation" }]);
    render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} />);

    rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));

    expect(client.fetchTags).toHaveBeenCalled();
    expect(client.fetchPhotoTags).toHaveBeenCalledWith("1");

    const menu = await waitFor(() => document.querySelector(".tag-menu"));
    await waitFor(() => expect(within(menu).getByText("Vacation")).toBeInTheDocument());
    expect(within(menu).getByText("Pets")).toBeInTheDocument();
    // Already-applied tags show a checkmark.
    const vacationItem = within(menu).getByText("Vacation").closest(".tag-menu-item");
    expect(vacationItem).toHaveClass("tag-menu-item-checked");
    const petsItem = within(menu).getByText("Pets").closest(".tag-menu-item");
    expect(petsItem).not.toHaveClass("tag-menu-item-checked");
  });

  it("tags a photo by clicking an unchecked catalog tag, and the menu stays open", async () => {
    render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} />);

    rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));
    const menu = await waitFor(() => document.querySelector(".tag-menu"));
    await waitFor(() => expect(within(menu).getByText("Vacation")).toBeInTheDocument());

    fireEvent.click(within(menu).getByText("Vacation"));

    await waitFor(() => expect(client.tagPhoto).toHaveBeenCalledWith("1", "tag-1"));
    // Still open, and the clicked item now shows as checked.
    expect(document.querySelector(".tag-menu")).toBeInTheDocument();
    await waitFor(() =>
      expect(within(menu).getByText("Vacation").closest(".tag-menu-item")).toHaveClass("tag-menu-item-checked")
    );
  });

  it("untags a photo by clicking an already-checked catalog tag", async () => {
    client.fetchPhotoTags.mockResolvedValue([{ id: "tag-1", name: "Vacation" }]);
    render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} />);

    rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));
    const menu = await waitFor(() => document.querySelector(".tag-menu"));
    await waitFor(() =>
      expect(within(menu).getByText("Vacation").closest(".tag-menu-item")).toHaveClass("tag-menu-item-checked")
    );

    fireEvent.click(within(menu).getByText("Vacation"));

    await waitFor(() => expect(client.untagPhoto).toHaveBeenCalledWith("1", "tag-1"));
    await waitFor(() =>
      expect(within(menu).getByText("Vacation").closest(".tag-menu-item")).not.toHaveClass("tag-menu-item-checked")
    );
  });

  it("closes the tag menu on an outside click", async () => {
    render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} />);

    rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));
    await waitFor(() => expect(document.querySelector(".tag-menu")).toBeInTheDocument());

    fireEvent.click(document.body);

    expect(document.querySelector(".tag-menu")).not.toBeInTheDocument();
  });

  it("closes the tag menu on Escape", async () => {
    render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} />);

    rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));
    await waitFor(() => expect(document.querySelector(".tag-menu")).toBeInTheDocument());

    fireEvent.keyDown(window, { key: "Escape" });

    expect(document.querySelector(".tag-menu")).not.toBeInTheDocument();
  });

  it("suppresses the browser's native context menu on a photo card", async () => {
    render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} />);

    const event = fireEvent.contextMenu(screen.getByAltText("beach.jpg").closest(".photo-card"));

    expect(event).toBe(false); // fireEvent returns false when preventDefault() was called
    // The right-click also kicks off the catalog/photo-tags fetches above --
    // flush those before the test ends so their resolution isn't a
    // state update outside of act().
    await act(async () => {});
  });

  it("switches the menu to a different photo on a second right-click without closing first", async () => {
    render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} />);

    rightClick(screen.getByAltText("beach.jpg").closest(".photo-card"));
    await waitFor(() => expect(client.fetchPhotoTags).toHaveBeenCalledWith("1"));

    rightClick(screen.getByAltText("mountain.jpg").closest(".photo-card"));

    await waitFor(() => expect(client.fetchPhotoTags).toHaveBeenCalledWith("2"));
    expect(document.querySelector(".tag-menu")).toBeInTheDocument();
  });

  it("renders no filename caption, and puts the path and description in a tooltip", () => {
    render(
      <PhotoGrid
        photos={[
          { id: "1", filename: "vacation/beach.jpg", description: "A sandy beach at sunset." },
          { id: "2", filename: "vacation/dunes.jpg" },
        ]}
        onSelect={() => {}}
      />
    );

    const [withDescription, withoutDescription] = screen.getAllByRole("tooltip");
    // The path appears only inside the tooltip, not as a tile caption.
    expect(screen.getAllByText("vacation/beach.jpg")).toHaveLength(1);
    expect(withDescription).toContainElement(screen.getByText("vacation/beach.jpg"));
    expect(withDescription).toHaveTextContent("A sandy beach at sunset.");
    // A photo without a description still gets a tooltip with its path.
    expect(withoutDescription).toHaveTextContent("vacation/dunes.jpg");
    expect(withoutDescription.querySelector(".photo-card-tooltip-description")).toBeNull();
  });

  it("flips the tooltip to the left of a tile at the right edge of the viewport", () => {
    render(<PhotoGrid photos={[{ id: "1", filename: "beach.jpg" }]} onSelect={() => {}} />);
    const card = document.querySelector(".photo-card");

    card.getBoundingClientRect = () => ({ left: 0, right: 200, top: 0, bottom: 200, width: 200, height: 200 });
    fireEvent.mouseEnter(card);
    expect(card.dataset.tooltipSide).toBe("right");

    card.getBoundingClientRect = () => ({
      left: window.innerWidth - 200,
      right: window.innerWidth,
      top: 0,
      bottom: 200,
      width: 200,
      height: 200,
    });
    fireEvent.mouseEnter(card);
    expect(card.dataset.tooltipSide).toBe("left");
  });

  it("shows the date and location in each tile's hover caption", () => {
    render(
      <PhotoGrid
        photos={[
          { id: "1", filename: "beach.jpg", created_at: "2019-03-10T12:00:00", location_name: "Boone, North Carolina" },
        ]}
        onSelect={() => {}}
      />
    );

    const overlay = document.querySelector(".photo-card-overlay");
    expect(overlay).toHaveTextContent(/2019/);
    expect(overlay).toHaveTextContent("Boone, North Carolina");
  });

  it("marks a tile loaded once its thumbnail arrives", () => {
    render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} />);
    const img = screen.getByAltText("beach.jpg");
    expect(img.closest(".photo-card")).not.toHaveClass("photo-card-loaded");

    fireEvent.load(img);

    expect(img.closest(".photo-card")).toHaveClass("photo-card-loaded");
  });

  it("groups consecutive photos into sections with a header and a count", () => {
    render(
      <PhotoGrid
        groupBy="folder"
        photos={[
          { id: "1", filename: "trip/a.jpg" },
          { id: "2", filename: "trip/b.jpg" },
          { id: "3", filename: "c.jpg" },
        ]}
        onSelect={() => {}}
      />
    );

    const headings = screen.getAllByRole("heading", { level: 2 });
    expect(headings.map((heading) => heading.textContent)).toEqual(["trip2", "(Root)1"]);
    expect(within(headings[0].closest("section")).getAllByRole("img")).toHaveLength(2);
  });

  it("shows a sidebar toggle in the section header stuck to the top of the viewport", () => {
    // jsdom has no layout: pretend the "trip" section straddles the top
    // edge of the viewport (i.e. its header is the stuck one).
    const rectSpy = vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function () {
      const stuck = this.dataset?.sectionId?.startsWith("trip@");
      return { top: stuck ? -100 : 500, bottom: stuck ? 300 : 900 };
    });
    const onToggleSidebar = vi.fn();
    try {
      render(
        <PhotoGrid
          groupBy="folder"
          photos={[
            { id: "1", filename: "trip/a.jpg" },
            { id: "2", filename: "c.jpg" },
          ]}
          onSelect={() => {}}
          onToggleSidebar={onToggleSidebar}
        />
      );

      const toggle = screen.getByRole("button", { name: "Toggle sidebar" });
      expect(toggle.closest("section")).toHaveAttribute("data-section-id", "trip@0");
      fireEvent.click(toggle);
      expect(onToggleSidebar).toHaveBeenCalledTimes(1);
    } finally {
      rectSpy.mockRestore();
    }
  });

  it("shows no sidebar toggle in a section header while none is stuck", () => {
    render(
      <PhotoGrid groupBy="folder" photos={[{ id: "1", filename: "trip/a.jpg" }]} onSelect={() => {}} onToggleSidebar={() => {}} />
    );

    expect(screen.queryByRole("button", { name: "Toggle sidebar" })).not.toBeInTheDocument();
  });

  describe("infinite scroll", () => {
    let observers;

    beforeEach(() => {
      observers = [];
      vi.stubGlobal(
        "IntersectionObserver",
        class {
          constructor(callback) {
            this.callback = callback;
            this.disconnected = false;
            observers.push(this);
          }
          observe() {}
          disconnect() {
            this.disconnected = true;
          }
        }
      );
    });

    afterEach(() => {
      vi.unstubAllGlobals();
    });

    function scrollToBottom() {
      const live = observers.filter((observer) => !observer.disconnected);
      act(() => live.forEach((observer) => observer.callback([{ isIntersecting: true }])));
    }

    const many = Array.from({ length: BATCH_SIZE + 5 }, (_, index) => ({
      id: String(index),
      filename: `photo-${index}.jpg`,
    }));

    it("renders one batch, then the rest when the bottom scrolls into view", () => {
      render(<PhotoGrid photos={many} onSelect={() => {}} />);
      expect(screen.getAllByRole("img")).toHaveLength(BATCH_SIZE);
      expect(screen.queryByAltText(`photo-${BATCH_SIZE}.jpg`)).not.toBeInTheDocument();

      scrollToBottom();

      expect(screen.getAllByRole("img")).toHaveLength(BATCH_SIZE + 5);
      // Nothing left to load: the sentinel is gone.
      expect(document.querySelector(".photo-grid-sentinel")).not.toBeInTheDocument();
    });

    it("doesn't observe anything when the whole list fits in the first batch", () => {
      render(<PhotoGrid photos={PHOTOS} onSelect={() => {}} />);
      expect(observers).toHaveLength(0);
    });
  });
});

describe("PhotoGrid descriptions", () => {
  it("fetches a description only once the pointer rests on a tile", async () => {
    vi.useFakeTimers();
    const fetchPhoto = vi.spyOn(client, "fetchPhoto").mockResolvedValue({ description: "A quiet lake." });
    render(<PhotoGrid photos={[{ id: "lake", filename: "lake.jpg" }]} onSelect={() => {}} />);
    const card = document.querySelector(".photo-card");

    fireEvent.mouseEnter(card);
    fireEvent.mouseLeave(card);
    await act(() => vi.advanceTimersByTimeAsync(500));
    expect(fetchPhoto).not.toHaveBeenCalled();

    fireEvent.mouseEnter(card);
    await act(() => vi.advanceTimersByTimeAsync(500));
    expect(fetchPhoto).toHaveBeenCalledWith("lake");
    expect(card.querySelector(".photo-card-tooltip-description")).toHaveTextContent("A quiet lake.");
    vi.useRealTimers();
    fetchPhoto.mockRestore();
  });
});
