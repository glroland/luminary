import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import DisplayPage, { displayUrl, readToken } from "./DisplayPage.jsx";

const TOKEN = "display-token-1234567";

function imageResponse(id, seconds = 60) {
  return new Response(new Blob(["x"], { type: "image/jpeg" }), {
    status: 200,
    headers: { "X-Luminary-Display-Seconds": String(seconds), "X-Luminary-Photo-Id": id },
  });
}

async function flush() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
}

describe("DisplayPage", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    window.history.replaceState(null, "", `/display#token=${TOKEN}`);
    URL.createObjectURL = vi.fn(() => `blob:fake-${Math.random()}`);
    URL.revokeObjectURL = vi.fn();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("reads the token from the fragment only", () => {
    expect(readToken("#token=display-token-1234567")).toBe(TOKEN);
    expect(readToken("#token=short")).toBeNull();
    expect(readToken("")).toBeNull();
    expect(displayUrl(TOKEN, "https://x.test")).toBe(`https://x.test/display#token=${TOKEN}`);
  });

  it("shows a message and never calls the API without a valid token", async () => {
    window.history.replaceState(null, "", "/display");
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    render(<DisplayPage />);
    await flush();
    expect(screen.getByText("This link isn't valid.")).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("shows an image fetched with the Bearer header, then the next one after the interval", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(imageResponse("p1", 90))
      .mockResolvedValueOnce(imageResponse("p2", 90));
    vi.stubGlobal("fetch", fetchMock);
    const { container } = render(<DisplayPage />);
    await flush();
    expect(container.querySelectorAll("img")).toHaveLength(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(init.headers.Authorization).toBe(`Bearer ${TOKEN}`);
    expect(url).not.toContain(TOKEN); // never in the URL
    expect(url).not.toContain("exclude");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(89_000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[1][0]).toContain("exclude=p1");
    expect(container.querySelectorAll("img")).toHaveLength(2);
  });

  it("explains an empty album and retries after the interval", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(null, { status: 204, headers: { "X-Luminary-Display-Seconds": "120" } }))
      .mockResolvedValueOnce(imageResponse("p1"));
    vi.stubGlobal("fetch", fetchMock);
    const { container } = render(<DisplayPage />);
    await flush();
    expect(screen.getByText("There are no photos in this album yet.")).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(120_000);
    });
    expect(container.querySelectorAll("img")).toHaveLength(1);
    expect(screen.queryByText(/no photos/)).not.toBeInTheDocument();
  });

  it("stops for good when the token has been revoked", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 401 }));
    vi.stubGlobal("fetch", fetchMock);
    render(<DisplayPage />);
    await flush();
    expect(screen.getByText("This link is no longer valid.")).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(600_000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("keeps the current image and retries after a network error", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(imageResponse("p1", 10))
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(imageResponse("p2", 10));
    vi.stubGlobal("fetch", fetchMock);
    const { container } = render(<DisplayPage />);
    await flush();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(container.querySelectorAll("img")).toHaveLength(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(container.querySelectorAll("img")).toHaveLength(2);
  });

  it("goes full screen on click", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(imageResponse("p1")));
    const request = vi.fn();
    document.documentElement.requestFullscreen = request;
    render(<DisplayPage />);
    await flush();
    fireEvent.click(screen.getByTestId("display-page"));
    expect(request).toHaveBeenCalled();
  });
});

describe("mount prefix", () => {
  afterEach(() => document.querySelector('meta[name="luminary-base"]')?.remove());

  it("fetches images through the prefix", async () => {
    const meta = document.createElement("meta");
    meta.name = "luminary-base";
    meta.content = "/luminary/";
    document.head.appendChild(meta);
    window.location.hash = "#token=abcdefghijklmnop";
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 401 }));
    vi.stubGlobal("fetch", fetchMock);

    render(<DisplayPage />);
    await screen.findByText("This link is no longer valid.");

    expect(fetchMock.mock.calls[0][0]).toMatch(/^\/luminary\/api\/remote\/album\/image\?/);
    vi.unstubAllGlobals();
    window.location.hash = "";
  });

  it("puts the public prefix in the shareable link", async () => {
    const meta = document.createElement("meta");
    meta.name = "luminary-base";
    meta.content = "/luminary/";
    document.head.appendChild(meta);
    expect(displayUrl(TOKEN, "https://x.test")).toBe(`https://x.test/luminary/display#token=${TOKEN}`);
  });
});
