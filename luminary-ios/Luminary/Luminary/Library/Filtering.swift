import Foundation

// The web gallery's sidebar filters, sorting and grouping (App.jsx,
// Sidebar.jsx, locations.js, individuals.js, trips.js), as pure functions.

/// One filter at a time, as in the web app: choosing one replaces the last.
nonisolated enum PhotoFilter: Hashable, Sendable {
    case all
    case date(String)  // "2024", "2024-05" or "2024-05-14"
    case tag(String)
    case album(String)
    case trip(String)
    case individual(String)
    case unmatched
    case location(String)  // path joined by locationSeparator
    case locationUnknown
    case mapSelection(Set<String>)
    case folder(String)  // "" is the photos root itself
    case search([String])  // the chat's results, best first
    case type(MediaType)

    /// Whether the server has to say which photos belong.
    var needsServerIds: Bool {
        switch self {
        case .tag, .album, .trip, .individual, .unmatched: true
        default: false
        }
    }
}

nonisolated enum MediaType: String, Sendable, CaseIterable {
    case photo, video
    var label: String { self == .photo ? "Photos" : "Movies" }
}

nonisolated enum GallerySort: String, Sendable, CaseIterable, Identifiable {
    case dateDescending, dateAscending, filenameAscending, filenameDescending, folderAscending, folderDescending
    var id: String { rawValue }

    var label: String {
        switch self {
        case .dateDescending: "Date (newest first)"
        case .dateAscending: "Date (oldest first)"
        case .filenameAscending: "Filename (A-Z)"
        case .filenameDescending: "Filename (Z-A)"
        case .folderAscending: "Folder (A-Z)"
        case .folderDescending: "Folder (Z-A)"
        }
    }
}

nonisolated enum Grouping: Sendable { case month, folder, day, none }

nonisolated struct PhotoSection: Identifiable, Sendable, Equatable {
    var id: String
    var title: String?
    var photos: [Photo]
}

nonisolated func directory(of filename: String) -> String {
    guard let slash = filename.lastIndex(of: "/") else { return "" }
    return String(filename[..<slash])
}

nonisolated let locationSeparator = "\u{1f}"

/// Country, state, city; the United States is skipped so a US photo starts at
/// its state. Nil means "Location Unknown".
nonisolated func locationPath(of photo: Photo) -> [String]? {
    guard let country = photo.locationCountry, !country.isEmpty else { return nil }
    var parts = country == "United States" ? [] : [country]
    for part in [photo.locationState, photo.locationCity] {
        if let part, !part.isEmpty { parts.append(part) }
    }
    return parts.isEmpty ? nil : parts
}

/// The photos a filter shows, sorted. `serverIds` answers the filters that
/// only the server can (nil while loading, which shows nothing).
nonisolated func filteredPhotos(
    _ photos: [Photo], filter: PhotoFilter, sort: GallerySort, serverIds: [String]?
) -> [Photo] {
    let matches: [Photo]
    switch filter {
    case .all:
        matches = photos
    case .search(let ids):
        // Results keep the order the search gave them.
        let byId = Dictionary(photos.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        return ids.compactMap { byId[$0] }
    case .trip:
        // A trip keeps its own chronological order, never the sort control's.
        let byId = Dictionary(photos.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        return (serverIds ?? []).compactMap { byId[$0] }
    case .tag, .album, .individual, .unmatched:
        let wanted = Set(serverIds ?? [])
        matches = photos.filter { wanted.contains($0.id) }
    case .date(let key):
        matches = photos.filter {
            guard let day = WallClock.dayKey($0.createdAt) else { return false }
            return day == key || day.hasPrefix(key + "-")
        }
    case .location(let key):
        matches = photos.filter {
            guard let path = locationPath(of: $0)?.joined(separator: locationSeparator) else { return false }
            return path == key || path.hasPrefix(key + locationSeparator)
        }
    case .locationUnknown:
        matches = photos.filter { locationPath(of: $0) == nil }
    case .mapSelection(let ids):
        matches = photos.filter { ids.contains($0.id) }
    case .folder(let folder):
        matches = photos.filter {
            let path = directory(of: $0.filename)
            return path == folder || (!folder.isEmpty && path.hasPrefix(folder + "/"))
        }
    case .type(let type):
        matches = photos.filter { (type == .video) == $0.isVideo }
    }
    return sorted(matches, by: sort)
}

nonisolated func sorted(_ photos: [Photo], by order: GallerySort) -> [Photo] {
    func byName(_ a: String, _ b: String) -> ComparisonResult { a.localizedStandardCompare(b) }
    switch order {
    case .dateAscending, .dateDescending:
        // The API's timestamps are all the same shape, so they sort as text.
        // Undated photos go last in either direction.
        let ascending = order == .dateAscending
        return photos.sorted { a, b in
            switch (a.createdAt, b.createdAt) {
            case (nil, nil): false
            case (nil, _): false
            case (_, nil): true
            case (let x?, let y?): ascending ? x < y : x > y
            }
        }
    case .filenameAscending:
        return photos.sorted { byName($0.filename, $1.filename) == .orderedAscending }
    case .filenameDescending:
        return photos.sorted { byName($0.filename, $1.filename) == .orderedDescending }
    case .folderAscending, .folderDescending:
        let wanted: ComparisonResult = order == .folderAscending ? .orderedAscending : .orderedDescending
        return photos.sorted { a, b in
            let folders = byName(directory(of: a.filename), directory(of: b.filename))
            return folders == .orderedSame ? byName(a.filename, b.filename) == .orderedAscending : folders == wanted
        }
    }
}

nonisolated func grouping(for filter: PhotoFilter, sort: GallerySort) -> Grouping {
    if case .trip = filter { return .day }
    if case .search = filter { return .none }
    return switch sort {
    case .dateAscending, .dateDescending: .month
    case .folderAscending, .folderDescending: .folder
    case .filenameAscending, .filenameDescending: .none
    }
}

/// Runs of consecutive photos, so the list must already be in matching order.
nonisolated func sections(_ photos: [Photo], by grouping: Grouping) -> [PhotoSection] {
    guard grouping != .none else {
        return photos.isEmpty ? [] : [PhotoSection(id: "all", title: nil, photos: photos)]
    }
    var result: [PhotoSection] = []
    var currentKey: String?
    for photo in photos {
        let key: String
        switch grouping {
        case .month: key = WallClock.dayKey(photo.createdAt).map { String($0.prefix(7)) } ?? ""
        case .day: key = WallClock.dayKey(photo.createdAt) ?? ""
        case .folder: key = directory(of: photo.filename)
        case .none: key = ""
        }
        if key == currentKey {
            result[result.count - 1].photos.append(photo)
            continue
        }
        currentKey = key
        let title: String
        switch grouping {
        case .month:
            title = WallClock.format(photo.createdAt, .dateTime.month(.wide).year()) ?? "Undated"
        case .day:
            title = WallClock.format(photo.createdAt, .dateTime.weekday(.wide).month(.wide).day().year()) ?? "Undated"
        case .folder:
            title = key.isEmpty ? "(Root)" : key
        case .none:
            title = ""
        }
        result.append(PhotoSection(id: "\(result.count):\(key)", title: title, photos: [photo]))
    }
    return result
}
