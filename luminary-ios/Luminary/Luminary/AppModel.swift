import Foundation
import Observation
import WebKit

/// Where the app is: which server, and whether it lets us in.
@Observable
final class AppModel {
    enum Phase: Equatable {
        case checking
        case needsServer
        case needsLogin
        case ready
        case failed(String)
    }

    private(set) var phase: Phase = .checking
    private(set) var client: APIClient?
    private(set) var session: SessionInfo?
    private(set) var library: LibraryModel?

    private let defaults: UserDefaults
    private static let key = "serverURL"

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        client = defaults.string(forKey: Self.key).flatMap(APIClient.normalize).map { APIClient(base: $0) }
    }

    var serverText: String { client?.base.absoluteString ?? "" }

    /// No server: ask for one. Otherwise ask the server whether to sign in.
    func start() async {
        guard let client else {
            phase = .needsServer
            return
        }
        phase = .checking
        do {
            let info = try await client.sessionInfo()
            guard client == self.client else { return }
            apply(info)
        } catch {
            guard client == self.client else { return }
            phase = .failed(error.localizedDescription)
        }
    }

    /// Saves a server only once it has answered like a Luminary server.
    func connect(to text: String) async throws {
        guard let url = APIClient.normalize(text) else {
            throw APIError.unreachable("That doesn't look like a web address.")
        }
        let candidate = APIClient(base: url)
        let info = try await candidate.sessionInfo()
        if candidate != client {
            forget()
            client = candidate
        }
        defaults.set(url.absoluteString, forKey: Self.key)
        apply(info)
    }

    private func apply(_ info: SessionInfo) {
        session = info
        guard info.authenticated, let client else {
            library = nil
            phase = .needsLogin
            return
        }
        if library == nil {
            library = LibraryModel(client: client) { [weak self] in self?.sessionEnded() }
        }
        phase = .ready
    }

    private func sessionEnded() {
        library = nil
        ImageLoader.shared.clear()
        Task { await start() }
    }

    func login(password: String) async throws {
        guard let client else { return }
        apply(try await client.login(password: password))
    }

    /// Re-reads the session, e.g. after single sign-on set the cookie.
    func refreshSession() async {
        await start()
    }

    func signOut() async {
        try? await client?.logout()
        forget()
        await start()
    }

    /// Drops the session cookie and everything fetched with it.
    private func forget() {
        library = nil
        session = nil
        ImageLoader.shared.clear()
        if let client {
            let storage = HTTPCookieStorage.shared
            storage.cookies(for: client.url("/"))?.forEach(storage.deleteCookie)
        }
        WKWebsiteDataStore.default().removeData(
            ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(), modifiedSince: .distantPast, completionHandler: {})
    }
}
