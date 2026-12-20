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

// Albums in display order, as {album, depth}: top-level ones alphabetically,
// each followed by its sub-albums (alphabetically too), and so on down. An
// album whose parent isn't in the list counts as top-level.
export function albumTree(albums) {
  const sorted = [...albums].sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" }));
  const ids = new Set(albums.map((item) => item.id));
  const childrenOf = new Map();
  for (const album of sorted) {
    const key = ids.has(album.parent_id) ? album.parent_id : null;
    if (!childrenOf.has(key)) childrenOf.set(key, []);
    childrenOf.get(key).push(album);
  }
  const rows = [];
  const visit = (parentId, depth) => {
    for (const album of childrenOf.get(parentId) ?? []) {
      rows.push({ album, depth });
      visit(album.id, depth + 1);
    }
  };
  visit(null, 0);
  return rows;
}
