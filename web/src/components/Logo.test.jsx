import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Logo from "./Logo.jsx";

const flames = () => document.querySelector(".app-logo-flames").getAttribute("href");

describe("Logo", () => {
  let loaders;

  beforeEach(() => {
    loaders = [];
    vi.useFakeTimers();
    vi.stubGlobal(
      "Image",
      class {
        constructor() {
          loaders.push(this);
        }
      }
    );
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("shows the still frame and fetches the loop only when told to", async () => {
    const { rerender } = render(<Logo animate={false} />);
    await act(() => vi.advanceTimersByTimeAsync(1000));
    expect(loaders).toHaveLength(0);
    expect(flames()).toContain("still");

    rerender(<Logo animate />);
    await act(() => vi.advanceTimersByTimeAsync(0));
    expect(loaders).toHaveLength(1);
    expect(flames()).toContain("still");

    act(() => loaders[0].onload());
    expect(flames()).not.toContain("still");
  });

  it("waits for the thumbnails on screen", async () => {
    const tile = document.createElement("div");
    tile.className = "photo-card-media";
    const img = document.createElement("img");
    Object.defineProperty(img, "complete", { value: false, configurable: true });
    img.getBoundingClientRect = () => ({ top: 10, bottom: 110 });
    tile.append(img);
    document.body.append(tile);

    render(<Logo />);
    await act(() => vi.advanceTimersByTimeAsync(1000));
    expect(loaders).toHaveLength(0);

    Object.defineProperty(img, "complete", { value: true });
    await act(() => vi.advanceTimersByTimeAsync(300));
    expect(loaders).toHaveLength(1);
    tile.remove();
  });
});
