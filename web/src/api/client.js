import { appBase } from "../basePath.js";

const API_BASE = import.meta.env.VITE_API_BASE_URL || `${appBase()}/api`;

// Called when the API says the session has ended (401), so the app can ask
// who the user is again (auth.jsx). Not called for the login attempt itself.
let unauthorizedHandler = null;

export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = handler;
}

async function request(path, options = {}) {
  let response;
  try {
    // The session cookie is HttpOnly and same-origin, which fetch sends by default.
    response = await fetch(`${API_BASE}${path}`, options);
  } catch {
    throw new Error("Could not connect to the API. Is it running?");
  }

  if (response.status === 204) {
    return null;
  }

  const isJson = (response.headers.get("content-type") || "").includes("application/json");
  const data = isJson ? await response.json().catch(() => null) : null;

  if (!response.ok) {
    if (response.status === 401 && unauthorizedHandler && !path.startsWith("/auth/login")) {
      unauthorizedHandler();
    }
    if (response.status === 403 && !data?.detail) {
      throw new Error("Administrator access is required.");
    }
    throw new Error(data?.detail || `Could not connect to the API (HTTP ${response.status}).`);
  }

  return data;
}

// --- Sign-in (docs/security.md) ---

export async function fetchSession() {
  return request("/auth/session");
}

export async function login(password) {
  return request("/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password }),
  });
}

// Single sign-on (Keycloak) is a full-page redirect through the API, never a
// fetch: the browser goes to the IdP and comes back to `returnTo`.
export function oidcLoginUrl(returnTo = `${window.location.pathname}${window.location.search}`) {
  return `${API_BASE}/auth/oidc/login?return_to=${encodeURIComponent(returnTo)}`;
}

export function oidcChangePasswordUrl(returnTo = `${window.location.pathname}${window.location.search}`) {
  return `${API_BASE}/auth/oidc/change-password?return_to=${encodeURIComponent(returnTo)}`;
}

export function oidcLogoutUrl() {
  return `${API_BASE}/auth/oidc/logout`;
}

export function redirectTo(url) {
  window.location.assign(url);
}

export async function logout() {
  return request("/auth/logout", { method: "POST" });
}

export async function fetchPhotos() {
  const data = await request("/photos");
  return data.photos;
}

// One photo in full, including the description the list leaves out.
export async function fetchPhoto(photoId) {
  return request(`/photos/${photoId}`);
}

export async function deletePhoto(photoId) {
  await request(`/photos/${photoId}`, { method: "DELETE" });
}

export async function purgeDatabase() {
  await request("/purge", { method: "DELETE" });
}

export async function fetchAbout() {
  return request("/about");
}

// Sends one chat message. `photoId` is the photo open in the modal, which
// the model is then shown -- or null for a chat about the library as a
// whole (POST /api/chat).
//
// The server may answer with a normal JSON body, or (when
// LUMINARY_OPENAI_STREAMING is enabled server-side) a streamed
// application/x-ndjson body: one JSON object per line, {"text": ...} for
// each piece of the reply, {"boxes": [...]} when the model located
// something in the photo, {"search_results": [...]} when it searched the
// library. Which one it did is read from the response's own content-type,
// not decided here. Either way this resolves to
// {reply, boxes, searchResults} -- searchResults is the matching photo
// ids, best first, or null if the model didn't search this turn. Pass
// onChunk to also be notified of each reply piece as it arrives (never
// called for a JSON reply).
// The user's IANA timezone, so the chat model knows what "today" is for them.
function browserTimezone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
  } catch {
    return null;
  }
}

// `options`: `signal` stops the request (fetch's AbortError is thrown as
// is), `resume` answers a confirmation ({approved, state}), `onProgress`
// gets a slow tool's {index, label, done, total}, and `onConfirm` gets
// {name, arguments, state} when the turn stopped to ask first.
export async function chatAboutPhoto(photoId, message, history, onChunk, searchList = null, onTool = null, onSearchResults = null, options = {}) {
  const { signal, resume, onProgress, onConfirm } = options;
  let response;
  try {
    response = await fetch(`${API_BASE}${photoId ? `/photos/${photoId}/chat` : "/chat"}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message,
        history,
        search_list: searchList,
        timezone: browserTimezone(),
        confirm_slow_tools: Boolean(onConfirm),
        ...(resume ? { resume } : {}),
      }),
      signal,
    });
  } catch (err) {
    if (err?.name === "AbortError") throw err;
    throw new Error("Could not connect to the API. Is it running?");
  }

  const isJson = (response.headers.get("content-type") || "").includes("application/json");

  if (!response.ok) {
    const data = isJson ? await response.json().catch(() => null) : null;
    if (response.status === 401 && unauthorizedHandler) unauthorizedHandler();
    throw new Error(data?.detail || `Could not connect to the API (HTTP ${response.status}).`);
  }

  if (isJson) {
    const data = await response.json();
    return { reply: data.reply, boxes: data.boxes || [], searchResults: data.search_results ?? null };
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let full = "";
  let boxes = [];
  let searchResults = null;
  // A network chunk can end mid-line; keep the unfinished tail for the next.
  let pending = "";

  function handleLine(line) {
    if (!line.trim()) return;
    const event = JSON.parse(line);
    if (typeof event.text === "string") {
      full += event.text;
      onChunk?.(event.text);
    }
    // {index, name, arguments, status}: sent when the model calls a tool
    // ("running") and again when that call finishes ("done").
    if (event.tool) onTool?.(event.tool);
    if (event.progress) onProgress?.(event.progress);
    if (event.confirm) onConfirm?.(event.confirm);
    if (Array.isArray(event.boxes)) boxes = event.boxes;
    if (Array.isArray(event.search_results)) {
      searchResults = event.search_results;
      // Sent after every tool round that changed the list, so a caller can
      // show the narrowing as it happens rather than only the final list.
      onSearchResults?.(searchResults);
    }
  }

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    pending += decoder.decode(value, { stream: true });
    const lines = pending.split("\n");
    pending = lines.pop();
    lines.forEach(handleLine);
  }
  handleLine(pending + decoder.decode());
  return { reply: full, boxes, searchResults };
}

export async function fetchFaces(photoId) {
  const data = await request(`/photos/${photoId}/faces`);
  return data.faces;
}

export async function fetchIndividuals() {
  const data = await request("/individuals");
  return data.individuals;
}

// `kind` is "person" (the default) or "pet": a detected face can only be
// tagged to an individual of its own kind.
export async function createIndividual(name, kind = "person") {
  return request("/individuals", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, kind }),
  });
}

export async function tagFace(faceId, personId) {
  return request(`/faces/${faceId}/tag`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ person_id: personId }),
  });
}

export async function untagFace(faceId) {
  await request(`/faces/${faceId}/tag`, { method: "DELETE" });
}

// Turns this individual's auto tags among `faceIds` into manual ones. Resolves
// to the ids confirmed; the server skips manual, stale and unknown ones.
export async function confirmFaces(personId, faceIds) {
  const data = await request("/faces/confirm", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ person_id: personId, face_ids: faceIds }),
  });
  return data.face_ids;
}

// `changes` holds only what should change: { name?, group_id?, sort_order? }.
// An explicit null group_id / sort_order clears it. A bare string is a rename
// (kept for existing callers).
export async function updateIndividual(personId, changes) {
  const body = typeof changes === "string" ? { name: changes } : changes;
  return request(`/individuals/${personId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function fetchIndividualGroups() {
  const data = await request("/individual-groups");
  return data.groups;
}

export async function createIndividualGroup(name, sortOrder = null) {
  return request("/individual-groups", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, sort_order: sortOrder }),
  });
}

// `changes`: { name?, sort_order? } -- null sort_order clears the order.
export async function updateIndividualGroup(groupId, changes) {
  return request(`/individual-groups/${groupId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  });
}

export async function deleteIndividualGroup(groupId) {
  await request(`/individual-groups/${groupId}`, { method: "DELETE" });
}

export async function deleteIndividual(personId) {
  await request(`/individuals/${personId}`, { method: "DELETE" });
}

// Photo ids only -- what the sidebar's "By Individual" filter needs, and
// open to guests (fetchIndividualFaces below is Manage data).
export async function fetchIndividualPhotoIds(personId) {
  const data = await request(`/individuals/${personId}/photos`);
  return data.photo_ids;
}

export async function fetchIndividualFaces(personId) {
  const data = await request(`/individuals/${personId}/faces`);
  return data.faces;
}

export async function fetchUnmatchedPhotoIds() {
  const data = await request("/individuals/unmatched/photos");
  return data.photo_ids;
}

export async function fetchIndividualRejections(personId) {
  const data = await request(`/individuals/${personId}/rejections`);
  return data.faces;
}

export function rejectionThumbnailUrl(rejectionId) {
  return `${API_BASE}/rejections/${rejectionId}/thumbnail`;
}

export async function deleteRejection(rejectionId) {
  await request(`/rejections/${rejectionId}`, { method: "DELETE" });
}

export function individualThumbnailUrl(personId) {
  return `${API_BASE}/individuals/${personId}/thumbnail`;
}

export function faceThumbnailUrl(faceId) {
  return `${API_BASE}/faces/${faceId}/thumbnail`;
}

export async function fetchTrips() {
  const data = await request("/trips");
  return data.trips;
}

// Trips a user dismissed: hidden, and never recreated by detection.
export async function fetchDismissedTrips() {
  const data = await request("/trips?status=dismissed");
  return data.trips;
}

function json(method, body) {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

// `fields`: any of {name, cover_photo_id, kind}. An empty name or cover goes
// back to the generated/automatic one.
export async function updateTrip(tripId, fields) {
  return request(`/trips/${tripId}`, json("PATCH", fields));
}

// A trip made by hand, from photo ids and/or a date range (YYYY-MM-DD).
export async function createTrip({ name, photoIds = [], startDate = null, endDate = null }) {
  return request("/trips", json("POST", { name, photo_ids: photoIds, start_date: startDate, end_date: endDate }));
}

export async function addTripPhotos(tripId, photoIds) {
  return request(`/trips/${tripId}/photos/add`, json("POST", { photo_ids: photoIds }));
}

export async function removeTripPhotos(tripId, photoIds) {
  return request(`/trips/${tripId}/photos/remove`, json("POST", { photo_ids: photoIds }));
}

// Resolves to the surviving trip (whichever started first).
export async function mergeTrips(tripIds) {
  return request("/trips/merge", json("POST", { trip_ids: tripIds }));
}

// Photos from `at` (ISO date or date-time) on move to a new trip. Resolves
// to [original, new].
export async function splitTrip(tripId, at) {
  const data = await request(`/trips/${tripId}/split`, json("POST", { at }));
  return data.trips;
}

export async function dismissTrip(tripId) {
  await request(`/trips/${tripId}/dismiss`, { method: "POST" });
}

export async function restoreTrip(tripId) {
  return request(`/trips/${tripId}/restore`, { method: "POST" });
}

// Home locations trip detection compares photos with. Every change resolves
// to {home, rebuild_started}: false means another job was running and trips
// must be rebuilt by hand for it to take effect.
export async function fetchHomes() {
  const data = await request("/homes");
  return data.homes;
}

export async function createHome(fields) {
  return request("/homes", json("POST", fields));
}

export async function updateHome(homeId, fields) {
  return request(`/homes/${homeId}`, json("PATCH", fields));
}

export async function confirmHome(homeId) {
  return request(`/homes/${homeId}/confirm`, { method: "POST" });
}

export async function deleteHome(homeId) {
  return request(`/homes/${homeId}`, { method: "DELETE" });
}

// Ids of every photo in the trip, oldest first.
export async function fetchTripPhotoIds(tripId) {
  const data = await request(`/trips/${tripId}/photos`);
  return data.photo_ids;
}

// What the trip map draws: {stops, route, home, unlocated_count}.
export async function fetchTripLocations(tripId) {
  return request(`/trips/${tripId}/locations`);
}

export async function fetchTags() {
  const data = await request("/tags");
  return data.tags;
}

export async function createTag(name) {
  return request("/tags", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
}

export async function updateTag(tagId, name) {
  return request(`/tags/${tagId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
}

export async function deleteTag(tagId) {
  await request(`/tags/${tagId}`, { method: "DELETE" });
}

// The sidebar's "By Tag" filter: ids of every photo with this tag attached.
export async function fetchTagPhotoIds(tagId) {
  const data = await request(`/tags/${tagId}/photos`);
  return data.photo_ids;
}

export async function fetchPhotoTags(photoId) {
  const data = await request(`/photos/${photoId}/tags`);
  return data.tags;
}

export async function tagPhoto(photoId, tagId) {
  await request(`/photos/${photoId}/tags/${tagId}`, { method: "POST" });
}

export async function untagPhoto(photoId, tagId) {
  await request(`/photos/${photoId}/tags/${tagId}`, { method: "DELETE" });
}

// Downloads a CSV endpoint as a file, rather than navigating/opening a new
// tab -- fetched as a blob and handed to the browser via a throwaway
// <a download> element (clicked programmatically, then removed) so the
// download happens without ever leaving the page. Doesn't go through
// request() above since that assumes a JSON (or empty 204) body.
async function downloadCsv(path, filename) {
  let response;
  try {
    response = await fetch(`${API_BASE}${path}`);
  } catch {
    throw new Error("Could not connect to the API. Is it running?");
  }

  if (!response.ok) {
    const isJson = (response.headers.get("content-type") || "").includes("application/json");
    const data = isJson ? await response.json().catch(() => null) : null;
    throw new Error(data?.detail || `Could not connect to the API (HTTP ${response.status}).`);
  }

  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  try {
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  } finally {
    URL.revokeObjectURL(url);
  }
}

// mode: "all" (default), "exact" (byte-identical only) or "similar"
// (resized/re-encoded/reformatted only) -- see GET /api/photos/duplicates/csv.
export async function downloadDuplicatesCsv(mode = "all") {
  await downloadCsv(`/photos/duplicates/csv?mode=${encodeURIComponent(mode)}`, "duplicate_photos.csv");
}

// "similar"/"all" duplicate searches are a background job (too slow for one
// request on a big library): start it, watch `jobs.duplicates` from
// fetchJobs(), then download the finished CSV. "exact" stays the quick
// downloadDuplicatesCsv above.
export async function refreshDuplicates(mode = "all") {
  return request(`/duplicates/refresh?mode=${encodeURIComponent(mode)}`, { method: "POST" });
}

export async function downloadFinishedDuplicatesCsv() {
  await downloadCsv("/duplicates/csv", "duplicate_photos.csv");
}

// The per-tag "List" button on the management page: every path+filename
// with this tag attached. The download is named after the tag (reduced to
// filename-safe characters) so several tags' lists don't all land as the
// same file.
export async function downloadTagCsv(tag) {
  const slug = tag.name.trim().replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "") || "tag";
  await downloadCsv(`/tags/${tag.id}/photos/csv`, `${slug}.csv`);
}

// `rotation` (photos.rotation) and `version` (photos.checksum) are only cache
// keys; the API ignores them. A URL with a `version` is served as immutable
// for a year, so anything that changes the thumbnail (a turn, a re-sync that
// changed the file) must change the URL. Without one it's cached for an hour.
export function thumbnailUrl(photoId, rotation = 0, version = null) {
  const params = [];
  if (rotation) params.push(`r=${rotation}`);
  if (version) params.push(`v=${encodeURIComponent(String(version).slice(0, 16))}`);
  return `${API_BASE}/photos/${photoId}/thumbnail${params.length ? `?${params.join("&")}` : ""}`;
}

// Turn a still photo to `rotation` degrees clockwise (a multiple of 45, any
// sign). The file is never modified; resolves to the updated photo.
export async function setPhotoRotation(photoId, rotation) {
  return request(`/photos/${photoId}/rotation`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rotation }),
  });
}

// Where the API's connection to the photos backend stands: {status
// ("idle" | "connecting" | "ready" | "error"), message, steps: [{name,
// label, status, seconds}], error, elapsed_seconds}. Polled by the photo
// modal while an original is still loading.
export async function fetchBackendStatus() {
  return request("/backend/status");
}

export function originalUrl(photoId, rotation = 0) {
  return `${API_BASE}/photos/${photoId}/original${rotation ? `?r=${rotation}` : ""}`;
}

// Every background job (sync, face matching, descriptions, locations, pets, trips, duplicates) in one
// response -- `active` names the one that holds the server's single job
// slot, `cancelling` is true between a cancel request and the job actually
// stopping. All browsers see the same thing, not just the one that started
// the job. Starting a job while another is active rejects with HTTP 409.
export async function fetchJobs() {
  return request("/jobs");
}

export async function cancelJob() {
  return request("/jobs/cancel", { method: "POST" });
}

// Albums (albums.py): named, dynamic views. Membership is computed by the
// server each time an album's photos are fetched.
export async function fetchAlbums() {
  const data = await request("/albums?include_internal=true");
  return data.albums;
}

export async function createAlbum(body) {
  return request("/albums", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// `patch` holds only the fields to change; a null date clears it.
export async function updateAlbum(albumId, patch) {
  return request(`/albums/${albumId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
}

export async function deleteAlbum(albumId) {
  await request(`/albums/${albumId}`, { method: "DELETE" });
}

export async function fetchAlbumPhotoIds(albumId) {
  const data = await request(`/albums/${albumId}/photos`);
  return data.photo_ids;
}

export async function addAlbumPhotos(albumId, photoIds) {
  return request(`/albums/${albumId}/photos/add`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ photo_ids: photoIds }),
  });
}

export async function removeAlbumPhotos(albumId, photoIds) {
  return request(`/albums/${albumId}/photos/remove`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ photo_ids: photoIds }),
  });
}

// Photos added to an album by hand (the only ones removable one by one).
export async function fetchAlbumManualPhotoIds(albumId) {
  const data = await request(`/albums/${albumId}/manual-photos`);
  return data.photo_ids;
}

// Remote-access tokens (admin only): what a phone/tablet display presents to
// GET /api/remote/album/image to get random images from the album.
export async function fetchAlbumTokens(albumId) {
  const data = await request(`/albums/${albumId}/tokens`);
  return data.tokens;
}

// `body` may hold `token` (omit for a random one) and `label`.
export async function createAlbumToken(albumId, body = {}) {
  return request(`/albums/${albumId}/tokens`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function updateAlbumToken(albumId, token, patch) {
  return request(`/albums/${albumId}/tokens/${encodeURIComponent(token)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
}

export async function deleteAlbumToken(albumId, token) {
  await request(`/albums/${albumId}/tokens/${encodeURIComponent(token)}`, { method: "DELETE" });
}

// --- Notes on a photo ---

// Ids of every photo that has a note, for the gallery's badge.
export async function fetchNotedPhotoIds() {
  const data = await request("/notes/photos");
  return data.photo_ids;
}

export async function fetchPhotoNotes(photoId) {
  return request(`/photos/${photoId}/notes`);
}

export async function createNote(photoId, body) {
  return request(`/photos/${photoId}/notes`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ body }),
  });
}

export async function updateNote(noteId, body) {
  return request(`/notes/${noteId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ body }),
  });
}

export async function deleteNote(noteId) {
  await request(`/notes/${noteId}`, { method: "DELETE" });
}
