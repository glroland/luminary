import { useEffect, useState } from "react";
import { fetchPhoto } from "./api/client.js";

// GET /api/photos leaves descriptions out (they were most of its size), so one
// is fetched when something is about to show it, and kept for the page.
const cache = new Map();

export function clearDescriptions() {
  cache.clear();
}

// The description of `photo`, or null while unknown. Nothing is fetched until
// `wanted`; `refresh` asks again even if there is a cached copy.
export function useDescription(photo, wanted, { refresh = false } = {}) {
  const id = photo?.id;
  const given = photo?.description;
  const [fetched, setFetched] = useState(null);

  useEffect(() => {
    if (!wanted || !id || given !== undefined) return undefined;
    if (!refresh && cache.has(id)) {
      setFetched({ id, text: cache.get(id) });
      return undefined;
    }
    let cancelled = false;
    Promise.resolve(fetchPhoto(id))
      .then((full) => {
        if (!full) return;
        cache.set(id, full.description ?? null);
        if (!cancelled) setFetched({ id, text: full.description ?? null });
      })
      // Only the description is lost, so nothing to report.
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [id, given, wanted, refresh]);

  if (given !== undefined) return given;
  if (fetched && fetched.id === id) return fetched.text;
  return cache.get(id) ?? null;
}
