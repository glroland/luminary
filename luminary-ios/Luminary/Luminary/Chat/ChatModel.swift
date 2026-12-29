import Foundation
import Observation

/// The conversation. It lives as long as the library, so closing the chat
/// sheet loses nothing and a reply still arrives.
@Observable
final class ChatModel {
    private(set) var items: [ChatItem] = []
    private(set) var isSending = false
    private(set) var error: String?
    /// The last search, sent back with each message so it can be narrowed.
    private(set) var searchList: [SearchEntry]?
    /// What the model located in a photo, and which photo.
    private(set) var boxes: [ChatBox] = []
    private(set) var boxesPhotoId: String?
    var draft = ""
    /// The chat is on screen; nothing is read aloud otherwise.
    var isShown = false

    let speaker = Speaker()
    private var task: Task<Void, Never>?

    /// The running slow tool's progress.
    private(set) var progress: ToolProgress?
    /// The turn waiting on a confirmation: what to send again with the answer.
    private var pending: (photoId: String?, body: ChatRequestBody, state: String, spoken: Bool)?
    /// Matches the running turn has turned up so far.
    private var found = 0

    var turnedUpPhotos: Int { searchList?.count ?? 0 }

    /// `spoken`: the question was dictated, so the answer may be read aloud.
    func send(photoId: String?, library: LibraryModel, spoken: Bool) {
        let message = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !message.isEmpty, !isSending else { return }
        let body = ChatRequestBody(
            message: message, history: history(of: items), searchList: searchList,
            timezone: TimeZone.current.identifier)
        // Asking something else instead is a "no" to a waiting confirmation.
        settle(approved: false)
        items.append(.user(message))
        draft = ""
        run(photoId: photoId, body: body, library: library, spoken: spoken)
    }

    /// The answer to the confirmation on screen.
    func answer(_ approved: Bool, library: LibraryModel) {
        guard let pending, !isSending else { return }
        var body = pending.body
        body.searchList = searchList
        body.resume = ChatResume(approved: approved, state: pending.state)
        settle(approved: approved)
        run(photoId: pending.photoId, body: body, library: library, spoken: pending.spoken)
    }

    /// Ends the running turn, keeping what it has found. Dropping the
    /// connection is what stops the work on the server.
    func stop() {
        guard isSending else { return }
        task?.cancel()
        speaker.stop()
        items.append(.assistant(
            found > 0 ? "Stopped. The search results show what was found up to then." : "Stopped."))
        progress = nil
        isSending = false
    }

    private func settle(approved: Bool) {
        pending = nil
        items = items.map {
            if case .confirm(let request, nil) = $0 { .confirm(request, approved: approved) } else { $0 }
        }
    }

    private func run(photoId: String?, body: ChatRequestBody, library: LibraryModel, spoken: Bool) {
        error = nil
        boxes = []
        boxesPhotoId = photoId
        progress = nil
        found = 0
        isSending = true
        speaker.stop()
        let aloud = spoken && UserDefaults.standard.object(forKey: Speaker.preference) as? Bool ?? true

        task = Task {
            var reply = ""
            var announced = false
            do {
                for try await event in library.client.chat(photoId: photoId, body: body) {
                    try Task.checkCancellation()
                    apply(event, to: &items)
                    switch event {
                    case .text(let piece): reply += piece
                    case .tool(let call):
                        progress = nil
                        // Silence feels long by voice, so say it's working.
                        if aloud, isShown, !announced, call.running, call.name.hasPrefix("search_") {
                            announced = true
                            speaker.say("Searching.")
                        }
                    case .boxes(let found): boxes = found
                    case .searchResults(let results):
                        found = results.count
                        searchList = results
                        library.showSearch(results)
                    case .progress(let step): progress = step
                    case .confirm(let request):
                        pending = (photoId, body, request.state, spoken)
                        reply = request.question
                    }
                }
                // A cancelled stream just ends, without throwing.
                try Task.checkCancellation()
                if aloud, isShown { speaker.say(speakable(reply)) }
            } catch is CancellationError {
                return  // stopped or cleared: a newer message may be on its way
            } catch APIError.unauthorized {
                library.sessionEnded()
            } catch {
                self.error = error.localizedDescription
            }
            progress = nil
            isSending = false
        }
    }

    func clear() {
        task?.cancel()
        pending = nil
        progress = nil
        speaker.stop()
        items = []
        searchList = nil
        boxes = []
        draft = ""
        error = nil
        isSending = false
    }
}
