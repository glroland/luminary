import CoreGraphics
import Foundation
import SwiftUI
import Testing
@testable import Luminary

private func photo(
    _ filename: String, date: String? = nil, country: String? = nil, state: String? = nil, city: String? = nil,
    kind: String = "image"
) -> Photo {
    Photo(
        id: filename, filename: filename, createdAt: date, locationCountry: country, locationState: state,
        locationCity: city, mediaKind: kind)
}

private let library = [
    photo("a/beach.jpg", date: "2024-05-31T23:30:00+00:00", country: "United States", state: "North Carolina", city: "Boone"),
    photo("a/b/clip.mp4", date: "2024-06-01T01:00:00+00:00", country: "France", city: "Paris", kind: "video"),
    photo("ab/other.jpg", date: "2019-01-02T10:00:00+00:00"),
    photo("root.jpg"),
]

private func ids(_ filter: PhotoFilter, sort: GallerySort = .dateDescending, server: [String]? = nil) -> [String] {
    filteredPhotos(library, filter: filter, sort: sort, serverIds: server).map(\.id)
}

struct FilterTests {
    @Test func dateUsesTheWallClockAtAnyDepth() {
        #expect(ids(.date("2024")) == ["a/b/clip.mp4", "a/beach.jpg"])
        #expect(ids(.date("2024-05")) == ["a/beach.jpg"])
        #expect(ids(.date("2024-05-31")) == ["a/beach.jpg"])
    }

    @Test func undatedPhotosSortLastEitherWay() {
        #expect(ids(.all).last == "root.jpg")
        #expect(ids(.all, sort: .dateAscending) == ["ab/other.jpg", "a/beach.jpg", "a/b/clip.mp4", "root.jpg"])
    }

    @Test func folderIncludesSubfoldersButNotNamesakes() {
        #expect(Set(ids(.folder("a"))) == ["a/beach.jpg", "a/b/clip.mp4"])
        #expect(ids(.folder("")) == ["root.jpg"])
    }

    @Test func locationSkipsTheUnitedStates() {
        #expect(locationTree(library).map(\.label) == ["France", "North Carolina"])
        #expect(ids(.location("North Carolina")) == ["a/beach.jpg"])
        #expect(ids(.location("France" + locationSeparator + "Paris")) == ["a/b/clip.mp4"])
        #expect(Set(ids(.locationUnknown)) == ["ab/other.jpg", "root.jpg"])
    }

    @Test func typeAndServerFilters() {
        #expect(ids(.type(.video)) == ["a/b/clip.mp4"])
        #expect(ids(.tag("t")) == [])
        #expect(ids(.tag("t"), server: ["root.jpg", "gone"]) == ["root.jpg"])
        #expect(ids(.trip("t"), server: ["root.jpg", "gone", "a/beach.jpg"]) == ["root.jpg", "a/beach.jpg"])
    }

    @Test func sectionsFollowTheSort() {
        let byMonth = sections(sorted(library, by: .dateDescending), by: .month)
        #expect(byMonth.map(\.photos.count) == [1, 1, 1, 1])
        #expect(byMonth.last?.title == "Undated")
        let byFolder = sections(sorted(library, by: .folderAscending), by: .folder)
        #expect(byFolder.map(\.title) == ["(Root)", "a", "a/b", "ab"])
    }
}

struct TreeTests {
    @Test func datesRunNewestYearFirstWithCounts() {
        let tree = dateTree(library)
        #expect(tree.map(\.id) == ["2024", "2019"])
        #expect(tree[0].count == 2)
        #expect(tree[0].children.map(\.id) == ["2024-05", "2024-06"])
        #expect(tree[0].children[0].children.map(\.label) == ["31"])
    }

    @Test func foldersNest() {
        let tree = folderTree(library)
        #expect(tree.map(\.id) == ["a", "ab"])
        #expect(tree[0].count == 2)
        #expect(tree[0].children.map(\.id) == ["a/b"])
    }

    @Test func individualsByGroupThenOrder() {
        let people = [
            Individual(id: "z", name: "Zed", sortOrder: 1),
            Individual(id: "a", name: "Ann"),
            Individual(id: "g", name: "Gil", groupId: "family"),
        ]
        let result = individualSections(people, groups: [
            IndividualGroup(id: "family", name: "Family"), IndividualGroup(id: "empty", name: "Empty"),
        ])
        #expect(result.sections.map(\.id) == ["family"])
        #expect(result.ungrouped.map(\.id) == ["z", "a"])
    }

    @Test func tripsByYearHideOutings() {
        let trips = [
            Trip(id: "1", name: "Old", kind: "trip", startAt: "2019-05-01T00:00:00"),
            Trip(id: "2", name: "New", kind: "trip", startAt: "2024-05-01T00:00:00"),
            Trip(id: "3", name: "Day", kind: "outing", startAt: "2025-01-01T00:00:00"),
        ]
        #expect(tripsByYear(trips, showOutings: false).map(\.year) == ["2024", "2019"])
        #expect(tripsByYear(trips, showOutings: true).map(\.year) == ["2025", "2024", "2019"])
    }
}

struct GeometryAndAddressTests {
    @Test func serverAddresses() {
        func normal(_ text: String) -> String? { APIClient.normalize(text)?.absoluteString }
        #expect(normal(" photos.example.com ") == "https://photos.example.com")
        #expect(normal("http://10.0.0.2:8080/") == "http://10.0.0.2:8080")
        #expect(normal("https://host/luminary/api/?x=1#y") == "https://host/luminary")
        #expect(normal("ftp://host") == nil)
        #expect(normal("not a url") == nil)
        #expect(APIClient(base: URL(string: "https://host/luminary")!).url("/photos").absoluteString
            == "https://host/luminary/api/photos")
    }

    @Test func quarterTurnMovesABox() {
        let (box, canvas) = rotatedBox(
            CGRect(x: 0, y: 0, width: 10, height: 20), in: CGSize(width: 100, height: 50), degrees: 90)
        #expect(Int(canvas.width.rounded()) == 50 && Int(canvas.height.rounded()) == 100)
        #expect(Int(box.minX.rounded()) == 30 && Int(box.minY.rounded()) == 0)
        #expect(Int(box.width.rounded()) == 20 && Int(box.height.rounded()) == 10)
    }

    @Test func nearbyPhotosShareABubble() {
        var near = photo("a"), also = photo("b"), far = photo("c")
        (near.latitude, near.longitude) = (1, 1)
        (also.latitude, also.longitude) = (2, 2)
        (far.latitude, far.longitude) = (500, 500)
        let clusters = clusterPhotos([near, also, far, photo("none")]) { CGPoint(x: $0, y: $1) }
        #expect(clusters.map(\.count).sorted() == [1, 2])
    }
}

/// Answers as a server with two albums, the second of them the default.
private nonisolated final class AlbumServer: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        let body = switch request.url!.path {
        case "/api/photos": #"{"photos":[{"id":"1","filename":"in.jpg"},{"id":"2","filename":"out.jpg"}]}"#
        case "/api/albums":
            #"{"albums":[{"id":"a","name":"Other","is_default":false},{"id":"b","name":"Family","is_default":true}]}"#
        case "/api/albums/b/photos": #"{"photo_ids":["1"]}"#
        case "/api/tags": #"{"tags":[]}"#
        case "/api/trips": #"{"trips":[]}"#
        case "/api/individuals": #"{"individuals":[]}"#
        case "/api/individual-groups": #"{"groups":[]}"#
        default: "{}"
        }
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

@MainActor
struct DefaultAlbumTests {
    @Test func opensOnTheDefaultAlbumOnlyOnce() async {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AlbumServer.self]
        let client = APIClient(base: URL(string: "https://host")!, session: URLSession(configuration: configuration))
        let library = LibraryModel(client: client) {}

        await library.load()
        #expect(library.filter == .album("b"))
        #expect(library.visible.map(\.id) == ["1"])

        // A reload (pull to refresh) doesn't pull the gallery back to it.
        library.select(.all)
        await library.load()
        #expect(library.filter == .all)
    }
}

@MainActor
struct ViewerPagingTests {
    /// A neighbouring page must already be on the details when it slides in.
    @Test func otherPagesFollowTheCurrentOne() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [AlbumServer.self]
        let client = APIClient(base: URL(string: "https://host")!, session: URLSession(configuration: configuration))
        let library = LibraryModel(client: client) {}
        let state = ViewerState(currentID: "other")
        state.showingDetails = true

        let scene = try #require(UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.first)
        let window = UIWindow(windowScene: scene)
        window.rootViewController = UIHostingController(rootView: PhotoScreens(
            photo: Photo(id: "1", filename: "a.jpg"), showFaces: false, state: state, chromeShown: false, onTap: {}
        ).environment(library))
        window.makeKeyAndVisible()
        defer { window.isHidden = true }

        func scroller(_ view: UIView) -> UIScrollView? {
            if let scroll = view as? UIScrollView, !(view is ZoomView), scroll.contentSize.height > scroll.bounds.height {
                return scroll
            }
            return view.subviews.lazy.compactMap(scroller).first
        }
        func offset() async throws -> (y: CGFloat, page: CGFloat) {
            try await Task.sleep(for: .seconds(1))
            let scroll = try #require(scroller(window))
            return (scroll.contentOffset.y + scroll.adjustedContentInset.top, scroll.bounds.height)
        }

        var now = try await offset()
        #expect(abs(now.y - now.page) < 2)

        state.currentID = "1"  // swiped to
        now = try await offset()
        #expect(state.showingDetails && abs(now.y - now.page) < 2)

        state.currentID = "other"
        state.showingDetails = false  // swiped back down on another photo
        now = try await offset()
        #expect(abs(now.y) < 2)
    }
}

struct ChatTests {
    @Test func parsesEveryKindOfLineAndSkipsKeepalives() {
        #expect(ChatEvent.parse("") == nil)
        #expect(ChatEvent.parse(#"{"text": "Hi"}"#) == .text("Hi"))
        #expect(ChatEvent.parse(#"{"tool": {"index": 0, "name": "search_photos_by_text", "arguments": {"text": "dog", "path_only": true}, "status": "running"}}"#)
            == .tool(ToolCall(index: 0, name: "search_photos_by_text", arguments: ["text": "dog", "path_only": "true"], running: true)))
        #expect(ChatEvent.parse(#"{"search_results": [{"id": "a", "filename": "a.jpg", "score": 0.5}]}"#)
            == .searchResults([SearchEntry(id: "a", filename: "a.jpg", score: 0.5)]))
        #expect(ChatEvent.parse(#"{"boxes": [{"label": "dog", "x1": 1, "y1": 2, "x2": 3, "y2": 4}]}"#)
            == .boxes([ChatBox(label: "dog", x1: 1, y1: 2, x2: 3, y2: 4)]))
    }

    @Test func progressAndConfirmationsAreRead() {
        #expect(ChatEvent.parse(#"{"progress": {"index": 0, "label": "Comparing photos", "done": 8, "total": 40}}"#)
            == .progress(ToolProgress(label: "Comparing photos", done: 8, total: 40)))
        #expect(ChatEvent.parse(#"{"confirm": {"name": "locate_object", "arguments": {"object": "dog"}, "state": "s"}}"#)
            == .confirm(ConfirmRequest(name: "locate_object", arguments: ["object": "dog"], state: "s")))
    }

    @Test func anUnansweredQuestionGetsAPlaceholder() {
        let request = ConfirmRequest(name: "search_photos_semantic", arguments: [:], state: "s")
        #expect(history(of: [.user("snow"), .confirm(request, approved: false)]) == [
            ChatTurn(role: "user", text: "snow"), ChatTurn(role: "assistant", text: "(Not answered.)"),
        ])
    }

    @Test func aReplySplitByAToolCallGoesBackAsOne() {
        var items: [ChatItem] = [.user("find dogs")]
        var call = ToolCall(index: 0, name: "list_tags", arguments: [:], running: true)
        apply(.text("Looking"), to: &items)
        apply(.tool(call), to: &items)
        call.running = false
        apply(.tool(call), to: &items)
        apply(.text("Found "), to: &items)
        apply(.text("two."), to: &items)
        #expect(items == [.user("find dogs"), .assistant("Looking"), .tool(call), .assistant("Found two.")])
        #expect(history(of: items) == [
            ChatTurn(role: "user", text: "find dogs"), ChatTurn(role: "assistant", text: "Looking\nFound two."),
        ])
    }

    @Test func markdownIsNotReadAloud() {
        #expect(speakable("- **Two** in [Paris](luminary:trip/1)") == "Two in Paris")
    }

    @Test func searchResultsKeepTheirOrderUngrouped() {
        #expect(ids(.search(["root.jpg", "gone", "a/beach.jpg"])) == ["root.jpg", "a/beach.jpg"])
        #expect(grouping(for: .search([]), sort: .dateDescending) == .none)
    }
}

/// Answers every request with a canned chat stream.
private nonisolated final class ChatStub: URLProtocol {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}
    override func startLoading() {
        let chat = request.url?.path == "/api/chat"
        let body = chat
            ? """
            {"tool": {"index": 0, "name": "search_photos_by_tag", "arguments": {"name": "Dogs"}, "status": "running"}}

            {"search_results": [{"id": "a", "filename": "a.jpg", "score": 1}]}
            {"text": "Found one."}

            """
            : #"{"detail": "Sign in required"}"#
        let response = HTTPURLResponse(url: request.url!, statusCode: chat ? 200 : 401, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

struct ChatStreamTests {
    private var client: APIClient {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ChatStub.self]
        return APIClient(base: URL(string: "http://stub")!, session: URLSession(configuration: configuration))
    }
    private let body = ChatRequestBody(message: "dogs", history: [], searchList: nil, timezone: "UTC")

    @Test func streamsEventsInOrder() async throws {
        var events: [ChatEvent] = []
        for try await event in client.chat(photoId: nil, body: body) { events.append(event) }
        #expect(events.count == 3)
        #expect(events.last == .text("Found one."))
    }

    @Test func anExpiredSessionIsReportedAsSuch() async {
        await #expect(throws: APIError.unauthorized("Sign in required")) {
            for try await _ in client.chat(photoId: "x", body: body) {}
        }
    }
}
