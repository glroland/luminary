import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getInitialSidebarOpen, storeSidebarOpen } from "./sidebar.js";

function stubScreen(narrow) {
  vi.stubGlobal("matchMedia", () => ({ matches: narrow }));
}

describe("sidebar preference", () => {
  // Node's own experimental localStorage hides jsdom's, so supply one.
  beforeEach(() => {
    const items = new Map();
    vi.stubGlobal("localStorage", {
      getItem: (key) => items.get(key) ?? null,
      setItem: (key, value) => items.set(key, String(value)),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("starts open on a wide screen and closed on a narrow one", () => {
    stubScreen(false);
    expect(getInitialSidebarOpen()).toBe(true);
    stubScreen(true);
    expect(getInitialSidebarOpen()).toBe(false);
  });

  it("prefers the remembered choice over the screen's default", () => {
    stubScreen(false);
    storeSidebarOpen(false);
    expect(getInitialSidebarOpen()).toBe(false);
    stubScreen(true);
    storeSidebarOpen(true);
    expect(getInitialSidebarOpen()).toBe(true);
  });

  it("uses the default when storage is blocked", () => {
    stubScreen(false);
    vi.spyOn(window.localStorage, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(window.localStorage, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    expect(() => storeSidebarOpen(false)).not.toThrow();
    expect(getInitialSidebarOpen()).toBe(true);
  });
});
