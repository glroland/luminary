import Foundation
import Observation

/// Everything the gallery and the filter list show, for one server session.
@Observable
final class LibraryModel {
    let client: APIClient
    /// Called when the server says the session has ended.
    private let onUnauthorized: () -> Void

    private(set) var photos: [Photo] = []
    private(set) var tags: [Tag] = []
    private(set) var albums: [Album] = []
    private(set) var trips: [Trip] = []
    private(set) var individuals: [Individual] = []
    private(set) var groups: [IndividualGroup] = []

    private(set) var dates: [TreeNode] = []
    private(set) var folders: [TreeNode] = []
    private(set) var locations: [TreeNode] = []
    private(set) var rootFolderCount = 0
    private(set) var unknownLocationCount = 0
    private(set) var videoCount = 0

    private(set) var filter: PhotoFilter = .all
    var sort: GallerySort = .dateDescending { didSet { rebuild() } }
    /// What the gallery shows.
    private(set) var visible: [Photo] = []
    private(set) var sections: [PhotoSection] = []
    private var serverIds: [String]?

    private(set) var tripLocations: TripLocations?
    var selectedStop: Int? { didSet { rebuild() } }

    private(set) var isLoading = true
    private(set) var isLoadingFilter = false
    var errorMessage: String?

    let chat = ChatModel()
    /// Match scores (0-1) for the search results on show.
    private(set) var searchScores: [String: Double] = [:]

    /// Rows the user has opened in the filter list, kept while it is closed.
    var expanded: Set<String> = []
    var showOutings = UserDefaults.standard.bool(forKey: "showDayOutings") {
        didSet { UserDefaults.standard.set(showOutings, forKey: "showDayOutings") }
    }

    private var appliedDefaultAlbum = false
    private var filterTask: Task<Void, Never>?

    init(client: APIClient, onUnauthorized: @escaping () -> Void) {
        self.client = client
        self.onUnauthorized = onUnauthorized
    }

    func load() async {
        errorMessage = nil
        async let photos = client.photos()
        async let tags = client.tags()
        async let albums = client.albums()
        async let trips = client.trips()
        async let individuals = client.individuals()
        async let groups = client.groups()
        do {
            self.photos = try await photos
            index()
        } catch {
            report(error)
        }
        // Each list stands alone: one failing doesn't empty the others.
        do { self.tags = try await tags } catch { report(error) }
        do { self.albums = try await albums } catch { report(error) }
        do { self.trips = try await trips } catch { report(error) }
        do { self.individuals = try await individuals } catch { report(error) }
        do { self.groups = try await groups } catch { report(error) }

        // The default album opens the gallery, once, unless something was
        // already chosen.
        if !appliedDefaultAlbum, !self.albums.isEmpty || errorMessage == nil {
            appliedDefaultAlbum = true
            if filter == .all, let album = self.albums.first(where: { $0.isDefault == true }) {
                filter = .album(album.id)
            }
        }
        dropMissingFilter()
        await loadServerIds()
        isLoading = false
    }

    func select(_ newFilter: PhotoFilter) {
        filterTask?.cancel()
        filter = newFilter
        serverIds = nil
        tripLocations = nil
        selectedStop = nil  // rebuilds
        guard newFilter.needsServerIds else {
            isLoadingFilter = false
            return
        }
        filterTask = Task { await loadServerIds() }
    }

    func showSearch(_ results: [SearchEntry]) {
        searchScores = Dictionary(results.map { ($0.id, $0.score) }, uniquingKeysWith: max)
        select(.search(results.map(\.id)))
    }

    func sessionEnded() {
        chat.clear()
        onUnauthorized()
    }

    private func loadServerIds() async {
        let wanted = filter
        guard wanted.needsServerIds else {
            rebuild()
            return
        }
        isLoadingFilter = serverIds == nil
        rebuild()
        do {
            let ids: [String]
            switch wanted {
            case .tag(let id): ids = try await client.tagPhotoIds(id)
            case .album(let id): ids = try await client.albumPhotoIds(id)
            case .individual(let id): ids = try await client.individualPhotoIds(id)
            case .unmatched: ids = try await client.unmatchedPhotoIds()
            case .trip(let id):
                ids = try await client.tripPhotoIds(id)
                let places = try await client.tripLocations(id)
                if filter == wanted { tripLocations = places }
            default: ids = []
            }
            guard filter == wanted, !Task.isCancelled else { return }
            serverIds = ids
        } catch {
            guard filter == wanted else { return }
            report(error)
        }
        isLoadingFilter = false
        rebuild()
    }

    private func dropMissingFilter() {
        let gone: Bool
        switch filter {
        case .tag(let id): gone = !tags.contains { $0.id == id }
        case .album(let id): gone = !albums.contains { $0.id == id }
        case .trip(let id): gone = !trips.contains { $0.id == id }
        case .individual(let id): gone = !individuals.contains { $0.id == id }
        default: gone = false
        }
        if gone, errorMessage == nil { filter = .all }
    }

    private func index() {
        dates = dateTree(photos)
        folders = folderTree(photos)
        locations = locationTree(photos)
        rootFolderCount = photos.count { !$0.filename.contains("/") }
        unknownLocationCount = photos.count { locationPath(of: $0) == nil }
        videoCount = photos.count(where: \.isVideo)
    }

    private func rebuild() {
        var list = filteredPhotos(photos, filter: filter, sort: sort, serverIds: serverIds)
        if let stop = selectedStop, let stops = tripLocations?.stops, stops.indices.contains(stop) {
            let wanted = Set(stops[stop].photoIds)
            list = list.filter { wanted.contains($0.id) }
        }
        visible = list
        sections = Luminary.sections(list, by: grouping(for: filter, sort: sort))
    }

    private func report(_ error: Error) {
        if error is CancellationError { return }
        if case APIError.unauthorized = error {
            onUnauthorized()
            return
        }
        errorMessage = error.localizedDescription
    }

    var title: String {
        switch filter {
        case .all: return "All Images"
        case .date(let key):
            let parts = key.split(separator: "-").compactMap { Int($0) }
            return switch parts.count {
            case 2: "\(WallClock.monthName(parts[1])) \(parts[0])"
            case 3: "\(WallClock.monthName(parts[1])) \(parts[2]), \(parts[0])"
            default: key
            }
        case .tag(let id): return tags.first { $0.id == id }?.name ?? "Tag"
        case .album(let id): return albums.first { $0.id == id }?.name ?? "Album"
        case .trip(let id): return trips.first { $0.id == id }?.name ?? "Trip"
        case .individual(let id): return individuals.first { $0.id == id }?.name ?? "Individual"
        case .unmatched: return "Unknown / Unmatched"
        case .location(let key): return key.components(separatedBy: locationSeparator).last ?? key
        case .locationUnknown: return "Location Unknown"
        case .mapSelection(let ids): return "Map selection (\(ids.count))"
        case .folder(let folder): return folder.isEmpty ? "(Root)" : (folder as NSString).lastPathComponent
        case .type(let type): return type.label
        case .search: return "Search Results"
        }
    }

    var currentTrip: Trip? {
        guard case .trip(let id) = filter else { return nil }
        return trips.first { $0.id == id }
    }
}
