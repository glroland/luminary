// Whether the sidebar is open, remembered per browser in localStorage. It
// starts open, except on narrow screens where its column would leave little
// room for photos; an explicit choice wins over either default.
const STORAGE_KEY = "luminary.sidebarOpen";
// Keep in step with styles.css's narrow-screen breakpoint.
const NARROW_SCREEN = "(max-width: 700px)";

export function getInitialSidebarOpen() {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (stored === "1" || stored === "0") {
      return stored === "1";
    }
  } catch {
    // Storage is blocked; fall back to the default.
  }
  return !window.matchMedia?.(NARROW_SCREEN).matches;
}

export function storeSidebarOpen(open) {
  try {
    window.localStorage.setItem(STORAGE_KEY, open ? "1" : "0");
  } catch {
    // Not remembered; the toggle still works for this visit.
  }
}
