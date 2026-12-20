import React, { useCallback, useEffect, useRef, useState } from "react";

// Full-screen slideshow for one album, opened from the Albums page in a new
// tab at `/display#token=<album token>`. Shown *instead of* the app (see
// main.jsx): no session, no login. It talks only to
// GET /api/remote/album/image, presenting the token as a Bearer header.
//
// The token lives in the URL *fragment*, never the query string: browsers
// don't send a fragment to any server, so it stays out of nginx/router access
// logs and Referer headers, which is the reason the API itself refuses a
// `?token=`. The link is still a credential -- whoever holds it can see the
// album until the token is regenerated/deleted.

import { appBase } from "../basePath.js";

export const DISPLAY_PATH = "/display";
const RETRY_SECONDS = 30;
const MAX_BACKOFF_SECONDS = 300;
const HINT_MS = 4000;
const CURSOR_IDLE_MS = 3000;
const TOKEN_RE = /^[A-Za-z0-9_-]{16,128}$/;

export function displayUrl(token, origin = window.location.origin) {
  return `${origin}${appBase()}${DISPLAY_PATH}#token=${encodeURIComponent(token)}`;
}

export function readToken(hash = window.location.hash) {
  const value = new URLSearchParams(hash.replace(/^#/, "")).get("token");
  return value && TOKEN_RE.test(value) ? value : null;
}

// Longest side worth asking for: the screen, in device pixels.
function maxDimension() {
  const longest = Math.max(window.screen?.width ?? 0, window.screen?.height ?? 0, window.innerWidth, window.innerHeight);
  const pixels = Math.round(longest * (window.devicePixelRatio || 1));
  return Math.min(8192, Math.max(64, pixels));
}

export default function DisplayPage() {
  const token = readToken();
  // Two stacked layers crossfade: `current` indexes the visible one.
  const [layers, setLayers] = useState([null, null]);
  const [current, setCurrent] = useState(0);
  const [message, setMessage] = useState(token ? "Loading…" : "This link isn't valid.");
  const [hintVisible, setHintVisible] = useState(true);
  const [cursorHidden, setCursorHidden] = useState(false);

  const state = useRef({ lastId: null, shown: 0, urls: [null, null], timer: null, stopped: false, failures: 0, gen: 0 });
  const nextRef = useRef(() => {});

  const schedule = useCallback((seconds) => {
    const s = state.current;
    clearTimeout(s.timer);
    if (!s.stopped) s.timer = setTimeout(() => nextRef.current(), seconds * 1000);
  }, []);

  const showNext = useCallback(async () => {
    const s = state.current;
    if (s.stopped) return;
    // A cleanup (or StrictMode's second mount) bumps `gen`, orphaning a fetch still in flight.
    const gen = s.gen;
    const stale = () => s.stopped || s.gen !== gen;
    clearTimeout(s.timer);
    let seconds = RETRY_SECONDS;
    try {
      const params = new URLSearchParams({ max_dimension: String(maxDimension()) });
      if (s.lastId) params.set("exclude", s.lastId);
      const response = await fetch(`${appBase()}/api/remote/album/image?${params}`, {
        headers: { Authorization: `Bearer ${token}` },
        cache: "no-store",
      });
      if (stale()) return;
      const interval = Number(response.headers.get("X-Luminary-Display-Seconds"));
      if (response.status === 401) {
        s.stopped = true;
        setLayers([null, null]);
        setMessage("This link is no longer valid.");
        return;
      }
      if (response.status === 429) {
        seconds = Number(response.headers.get("Retry-After")) || RETRY_SECONDS;
        return;
      }
      if (response.status === 204) {
        s.failures = 0;
        seconds = interval > 0 ? interval : RETRY_SECONDS;
        setMessage("There are no photos in this album yet.");
        return;
      }
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const url = URL.createObjectURL(await response.blob());
      if (stale()) {
        URL.revokeObjectURL(url);
        return;
      }
      s.failures = 0;
      s.lastId = response.headers.get("X-Luminary-Photo-Id") || s.lastId;
      const target = s.shown === 0 && !s.urls[0] ? 0 : 1 - s.shown;
      if (s.urls[target]) URL.revokeObjectURL(s.urls[target]);
      s.urls[target] = url;
      s.shown = target;
      setLayers((prev) => prev.map((old, i) => (i === target ? url : old)));
      setCurrent(target);
      setMessage(null);
      seconds = interval > 0 ? interval : RETRY_SECONDS;
    } catch {
      // Network trouble or a 5xx: keep whatever is on screen and back off.
      s.failures += 1;
      seconds = Math.min(MAX_BACKOFF_SECONDS, RETRY_SECONDS * s.failures);
    } finally {
      if (!stale()) schedule(seconds);
    }
  }, [token, schedule]);
  nextRef.current = showNext;

  useEffect(() => {
    document.title = "Luminary display";
    if (!token) return undefined;
    const s = state.current;
    s.stopped = false;
    showNext();
    return () => {
      s.stopped = true;
      s.gen += 1;
      clearTimeout(s.timer);
      s.urls.forEach((u) => u && URL.revokeObjectURL(u));
      s.urls = [null, null];
    };
  }, [token, showNext]);

  // Keep the screen awake while displaying, where the browser supports it.
  useEffect(() => {
    let lock = null;
    let cancelled = false;
    const acquire = async () => {
      try {
        const got = await navigator.wakeLock?.request("screen");
        if (cancelled) got?.release();
        else lock = got ?? null;
      } catch {
        // Denied or unsupported: the display just may sleep.
      }
    };
    const onVisible = () => document.visibilityState === "visible" && acquire();
    acquire();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      cancelled = true;
      document.removeEventListener("visibilitychange", onVisible);
      lock?.release?.();
    };
  }, []);

  const toggleFullscreen = useCallback(() => {
    try {
      if (document.fullscreenElement) document.exitFullscreen?.();
      else document.documentElement.requestFullscreen?.();
    } catch {
      // Not allowed here: the page is still a full-window slideshow.
    }
  }, []);

  // Hint fades after a few seconds; the pointer hides when it stops moving.
  useEffect(() => {
    const hint = setTimeout(() => setHintVisible(false), HINT_MS);
    let idle = setTimeout(() => setCursorHidden(true), CURSOR_IDLE_MS);
    const onMove = () => {
      setCursorHidden(false);
      clearTimeout(idle);
      idle = setTimeout(() => setCursorHidden(true), CURSOR_IDLE_MS);
    };
    const onKey = (event) => {
      if (event.key === "f" || event.key === "F") toggleFullscreen();
      else if (event.key === " " || event.key === "ArrowRight") {
        event.preventDefault();
        nextRef.current();
      }
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("keydown", onKey);
    return () => {
      clearTimeout(hint);
      clearTimeout(idle);
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("keydown", onKey);
    };
  }, [toggleFullscreen]);

  return (
    <div
      className={`display-page${cursorHidden ? " display-page-idle" : ""}`}
      onClick={toggleFullscreen}
      data-testid="display-page"
    >
      {layers.map((url, i) =>
        url ? (
          <img
            key={i}
            className={`display-image${current === i ? " display-image-visible" : ""}`}
            src={url}
            alt=""
            draggable={false}
          />
        ) : null,
      )}
      {message && <p className="display-message">{message}</p>}
      {token && hintVisible && <p className="display-hint">Click or press F for full screen</p>}
    </div>
  );
}
