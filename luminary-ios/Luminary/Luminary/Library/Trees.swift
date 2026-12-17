import Foundation

/// A node of the date, location or folder tree. `id` is the filter's key.
nonisolated struct TreeNode: Identifiable, Sendable, Equatable {
    var id: String
    var label: String
    var count: Int
    var children: [TreeNode]
}

private nonisolated final class Builder {
    var count = 0
    var children: [String: Builder] = [:]

    func add(_ path: [String]) {
        var node = self
        for part in path {
            let next = node.children[part] ?? Builder()
            node.children[part] = next
            next.count += 1
            node = next
        }
    }

    func nodes(
        prefix: String?, separator: String, depth: Int,
        label: (String, Int) -> String, order: (String, String, Int) -> Bool
    ) -> [TreeNode] {
        children.keys.sorted { order($0, $1, depth) }.map { key in
            let child = children[key]!
            let id = prefix.map { $0 + separator + key } ?? key
            return TreeNode(
                id: id, label: label(key, depth), count: child.count,
                children: child.nodes(
                    prefix: id, separator: separator, depth: depth + 1, label: label, order: order))
        }
    }
}

private nonisolated func alphabetical(_ a: String, _ b: String, _ depth: Int) -> Bool {
    a.localizedStandardCompare(b) == .orderedAscending
}

/// Year (newest first), month, day.
nonisolated func dateTree(_ photos: [Photo]) -> [TreeNode] {
    let root = Builder()
    for photo in photos {
        if let day = WallClock.dayKey(photo.createdAt) { root.add(day.split(separator: "-").map(String.init)) }
    }
    return root.nodes(
        prefix: nil, separator: "-", depth: 0,
        label: { key, depth in
            switch depth {
            case 1: WallClock.monthName(Int(key) ?? 0)
            case 2: String(Int(key) ?? 0)
            default: key
            }
        },
        order: { a, b, depth in depth == 0 ? a > b : a < b })
}

nonisolated func folderTree(_ photos: [Photo]) -> [TreeNode] {
    let root = Builder()
    for photo in photos {
        let folder = directory(of: photo.filename)
        if !folder.isEmpty { root.add(folder.split(separator: "/").map(String.init)) }
    }
    return root.nodes(prefix: nil, separator: "/", depth: 0, label: { key, _ in key }, order: alphabetical)
}

nonisolated func locationTree(_ photos: [Photo]) -> [TreeNode] {
    let root = Builder()
    for photo in photos {
        if let path = locationPath(of: photo) { root.add(path) }
    }
    return root.nodes(
        prefix: nil, separator: locationSeparator, depth: 0, label: { key, _ in key }, order: alphabetical)
}

// MARK: Individuals and trips

/// Numbered first, ascending; then the rest by name.
nonisolated func inSidebarOrder(_ a: (Int?, String), _ b: (Int?, String)) -> Bool {
    switch (a.0, b.0) {
    case (let x?, let y?) where x != y: x < y
    case (_?, nil): true
    case (nil, _?): false
    default: a.1.localizedStandardCompare(b.1) == .orderedAscending
    }
}

nonisolated struct IndividualSection: Identifiable, Sendable, Equatable {
    var group: IndividualGroup
    var members: [Individual]
    var id: String { group.id }
}

nonisolated func individualSections(
    _ individuals: [Individual], groups: [IndividualGroup]
) -> (sections: [IndividualSection], ungrouped: [Individual]) {
    func ordered(_ list: [Individual]) -> [Individual] {
        list.sorted { inSidebarOrder(($0.sortOrder, $0.name), ($1.sortOrder, $1.name)) }
    }
    let sections = groups
        .sorted { inSidebarOrder(($0.sortOrder, $0.name), ($1.sortOrder, $1.name)) }
        .map { group in IndividualSection(group: group, members: ordered(individuals.filter { $0.groupId == group.id })) }
        .filter { !$0.members.isEmpty }
    let known = Set(groups.map(\.id))
    return (sections, ordered(individuals.filter { $0.groupId.map { !known.contains($0) } ?? true }))
}

nonisolated struct TripYear: Identifiable, Sendable, Equatable {
    var year: String
    var trips: [Trip]
    var id: String { year }
}

/// Newest year first, newest trip first within it, undated last.
nonisolated func tripsByYear(_ trips: [Trip], showOutings: Bool) -> [TripYear] {
    let shown = showOutings ? trips : trips.filter { $0.kind != "outing" }
    let groups = Dictionary(grouping: shown) { WallClock.dayKey($0.startAt).map { String($0.prefix(4)) } ?? "" }
    return groups.keys.sorted(by: >).map { year in
        TripYear(
            year: year.isEmpty ? "Undated" : year,
            trips: groups[year]!.sorted { ($0.startAt ?? "") > ($1.startAt ?? "") })
    }
}
