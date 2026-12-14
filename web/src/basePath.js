// Where the app is mounted. At a host's root that is "" (so every URL below is
// exactly what it always was); behind a path-prefixing proxy it is e.g.
// "/luminary". The value is NOT baked into the build: the web container's
// nginx rewrites <meta name="luminary-base"> in index.html per request, from
// the proxy's X-Forwarded-Prefix header (or APP_BASE_PATH), so one image
// serves every deployment. Anything the app builds an absolute path from
// (API calls, the /display link) goes through here; hashed assets are
// relative (vite `base: "./"`) and need nothing.

function normalize(value) {
  const path = String(value || "").trim().replace(/\/+$/, "");
  return /^\/[A-Za-z0-9._~\-/]*$/.test(path) ? path : "";
}

export function appBase() {
  if (typeof document === "undefined") return "";
  return normalize(document.querySelector('meta[name="luminary-base"]')?.getAttribute("content"));
}

// A pathname with the mount prefix removed ("/luminary/display" -> "/display").
export function stripBase(pathname) {
  const base = appBase();
  return base && (pathname === base || pathname.startsWith(`${base}/`))
    ? pathname.slice(base.length) || "/"
    : pathname;
}
