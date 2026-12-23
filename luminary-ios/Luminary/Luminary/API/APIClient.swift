import Foundation

nonisolated enum APIError: LocalizedError, Equatable {
    case unauthorized(String)
    case server(status: Int, message: String)
    case notLuminary
    case unreachable(String)

    var errorDescription: String? {
        switch self {
        case .unauthorized(let message): message
        case .server(_, let message): message
        case .notLuminary: "That address answered, but not like a Luminary server."
        case .unreachable(let reason): "Could not connect to the server. \(reason)"
        }
    }
}

/// The only thing that talks to the server. `base` is the address the web app
/// is opened at (e.g. https://host/luminary); the API is under `base/api`.
/// The session is the server's HttpOnly cookie, kept by the shared cookie
/// storage, which URLSession sends by itself.
nonisolated struct APIClient: Sendable, Equatable {
    let base: URL
    var session: URLSession = .shared

    static func == (lhs: APIClient, rhs: APIClient) -> Bool { lhs.base == rhs.base }

    /// Turns what someone typed into a server address: https is assumed, and
    /// a trailing slash, "/api", query or fragment is dropped.
    static func normalize(_ text: String) -> URL? {
        var value = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty, !value.contains(" ") else { return nil }
        if !value.contains("://") { value = "https://" + value }
        guard var parts = URLComponents(string: value),
              let scheme = parts.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = parts.host, !host.isEmpty else { return nil }
        parts.scheme = scheme
        parts.query = nil
        parts.fragment = nil
        parts.user = nil
        parts.password = nil
        var path = parts.path
        while path.hasSuffix("/") { path.removeLast() }
        if path == "/api" || path.hasSuffix("/api") { path.removeLast(4) }
        parts.path = path
        return parts.url
    }

    func url(_ path: String, query: [URLQueryItem] = []) -> URL {
        var text = base.absoluteString
        while text.hasSuffix("/") { text.removeLast() }
        var parts = URLComponents(string: text + "/api" + path)!
        if !query.isEmpty { parts.queryItems = query }
        return parts.url!
    }

    func thumbnailURL(_ photo: Photo) -> URL {
        var query: [URLQueryItem] = []
        if let rotation = photo.rotation, rotation != 0 { query.append(.init(name: "r", value: String(rotation))) }
        // `v` names the content, which makes the response cacheable for good.
        if let checksum = photo.checksum { query.append(.init(name: "v", value: String(checksum.prefix(16)))) }
        return url("/photos/\(photo.id)/thumbnail", query: query)
    }

    func thumbnailURL(photoId: String) -> URL { url("/photos/\(photoId)/thumbnail") }

    func originalURL(_ photo: Photo) -> URL {
        var query: [URLQueryItem] = []
        if let rotation = photo.rotation, rotation != 0 { query.append(.init(name: "r", value: String(rotation))) }
        return url("/photos/\(photo.id)/original", query: query)
    }

    func individualThumbnailURL(_ id: String) -> URL { url("/individuals/\(id)/thumbnail") }

    // MARK: Requests

    private func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch let error as URLError where error.code == .cancelled {
            throw CancellationError()
        } catch {
            throw APIError.unreachable(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else { throw APIError.notLuminary }
        guard (200..<300).contains(http.statusCode) else {
            struct Detail: Decodable { var detail: String }
            let message = (try? JSONDecoder().decode(Detail.self, from: data))?.detail
                ?? "The server answered with HTTP \(http.statusCode)."
            if http.statusCode == 401 { throw APIError.unauthorized(message) }
            throw APIError.server(status: http.statusCode, message: message)
        }
        return (data, http)
    }

    @concurrent
    private func decode<T: Decodable & Sendable>(_ request: URLRequest) async throws -> T {
        let (data, _) = try await send(request)
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        do {
            return try decoder.decode(T.self, from: data)
        } catch {
            throw APIError.notLuminary
        }
    }

    private func get<T: Decodable & Sendable>(_ path: String) async throws -> T {
        try await decode(URLRequest(url: url(path), cachePolicy: .reloadIgnoringLocalCacheData))
    }

    /// Last step of the app's SSO sign-in: the server answers with the session cookie.
    func redeemAppCode(_ code: String, verifier: String) async throws {
        var request = URLRequest(url: url("/auth/oidc/app-session"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(["code": code, "verifier": verifier])
        _ = try await send(request)
    }

    func sessionInfo() async throws -> SessionInfo { try await get("/auth/session") }

    func login(password: String) async throws -> SessionInfo {
        var request = URLRequest(url: url("/auth/login"))
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONEncoder().encode(["password": password])
        return try await decode(request)
    }

    func logout() async throws {
        var request = URLRequest(url: url("/auth/logout"))
        request.httpMethod = "POST"
        _ = try await send(request)
    }

    func about() async throws -> About { try await get("/about") }
    func photos() async throws -> [Photo] { try await (get("/photos") as PhotoList).photos }
    /// One photo in full; `photos()` leaves the descriptions out.
    func photo(_ id: String) async throws -> Photo { try await get("/photos/\(id)") }
    func tags() async throws -> [Tag] { try await (get("/tags") as TagList).tags }
    func albums() async throws -> [Album] { try await (get("/albums") as AlbumList).albums }
    func trips() async throws -> [Trip] { try await (get("/trips") as TripList).trips }
    func individuals() async throws -> [Individual] { try await (get("/individuals") as IndividualList).individuals }
    func groups() async throws -> [IndividualGroup] { try await (get("/individual-groups") as GroupList).groups }
    func tagPhotoIds(_ id: String) async throws -> [String] { try await (get("/tags/\(id)/photos") as PhotoIdList).photoIds }
    func albumPhotoIds(_ id: String) async throws -> [String] { try await (get("/albums/\(id)/photos") as PhotoIdList).photoIds }
    func tripPhotoIds(_ id: String) async throws -> [String] { try await (get("/trips/\(id)/photos") as PhotoIdList).photoIds }
    func tripLocations(_ id: String) async throws -> TripLocations { try await get("/trips/\(id)/locations") }
    func individualPhotoIds(_ id: String) async throws -> [String] {
        try await (get("/individuals/\(id)/photos") as PhotoIdList).photoIds
    }
    func unmatchedPhotoIds() async throws -> [String] {
        try await (get("/individuals/unmatched/photos") as PhotoIdList).photoIds
    }
    func faces(_ photoId: String) async throws -> [FaceBox] { try await (get("/photos/\(photoId)/faces") as FaceList).faces }
    func photoTags(_ photoId: String) async throws -> [PhotoTag] {
        try await (get("/photos/\(photoId)/tags") as PhotoTagList).tags
    }

    /// A chat reply as it arrives. With no photo, the chat is about the library.
    func chat(photoId: String?, body: ChatRequestBody) -> AsyncThrowingStream<ChatEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    var request = URLRequest(url: url(photoId.map { "/photos/\($0)/chat" } ?? "/chat"))
                    request.httpMethod = "POST"
                    request.setValue("application/json", forHTTPHeaderField: "Content-Type")
                    request.httpBody = try JSONEncoder().encode(body)
                    // A model can think for a while before its first word.
                    request.timeoutInterval = 300
                    let (bytes, response) = try await session.bytes(for: request)
                    guard let http = response as? HTTPURLResponse else { throw APIError.notLuminary }
                    guard http.statusCode == 200 else {
                        var data = Data()
                        for try await byte in bytes { data.append(byte) }
                        struct Detail: Decodable { var detail: String }
                        let message = (try? JSONDecoder().decode(Detail.self, from: data))?.detail
                            ?? "The server answered with HTTP \(http.statusCode)."
                        if http.statusCode == 401 { throw APIError.unauthorized(message) }
                        throw APIError.server(status: http.statusCode, message: message)
                    }
                    for try await line in bytes.lines {
                        if let event = ChatEvent.parse(line) { continuation.yield(event) }
                    }
                    continuation.finish()
                } catch let error as URLError {
                    continuation.finish(
                        throwing: error.code == .cancelled
                            ? CancellationError() : APIError.unreachable(error.localizedDescription))
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    func data(from url: URL) async throws -> Data { try await send(URLRequest(url: url)).0 }

    /// Saves a photo's original under its own file name, for sharing.
    func download(_ photo: Photo) async throws -> URL {
        let (temporary, response): (URL, URLResponse)
        do {
            (temporary, response) = try await session.download(from: url("/photos/\(photo.id)/original"))
        } catch {
            throw APIError.unreachable(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
            throw APIError.server(status: (response as? HTTPURLResponse)?.statusCode ?? 0, message: "Download failed.")
        }
        let folder = FileManager.default.temporaryDirectory.appending(path: "share/\(photo.id)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        var name = (photo.filename as NSString).lastPathComponent
        // The server converts HEIC to JPEG, so name it for what it is.
        if http.mimeType == "image/jpeg", !["jpg", "jpeg"].contains((name as NSString).pathExtension.lowercased()) {
            name = (name as NSString).deletingPathExtension + ".jpg"
        }
        let target = folder.appending(path: name)
        try? FileManager.default.removeItem(at: target)
        try FileManager.default.moveItem(at: temporary, to: target)
        return target
    }
}
