// Albums `album` may inherit from: every other one that doesn't already
// inherit from it, directly or through others (that would be a loop).
export function parentChoices(album, albums) {
  const byId = new Map(albums.map((item) => [item.id, item]));
  const leadsBack = (item) => {
    const seen = new Set();
    for (let current = item; current && !seen.has(current.id); current = byId.get(current.parent_id)) {
      if (current.id === album.id) return true;
      seen.add(current.id);
    }
    return false;
  };
  return albums.filter((item) => !leadsBack(item));
}
