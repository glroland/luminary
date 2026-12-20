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

    var turnedUpPhotos: Int { searchList?.count ?? 0 }

    /// `spoken`: the question was dictated, so the answer may be read aloud.
    func send(photoId: String?, library: LibraryModel, spoken: Bool) {
        let message = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !message.isEmpty, !isSending else { return }
        let body = ChatRequestBody(
            message: message, history: history(of: items), searchList: searchList,
            timezone: TimeZone.current.identifier)
        items.append(.user(message))
        draft = ""
        error = nil
        boxes = []
        boxesPhotoId = photoId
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
                        // Silence feels long by voice, so say it's working.
                        if aloud, isShown, !announced, call.running, call.name.hasPrefix("search_") {
                            announced = true
                            speaker.say("Searching.")
                        }
                    case .boxes(let found): boxes = found
                    case .searchResults(let results):
                        searchList = results
                        library.showSearch(results)
                    }
                }
                // A cancelled stream just ends, without throwing.
                try Task.checkCancellation()
                if aloud, isShown { speaker.say(speakable(reply)) }
            } catch is CancellationError {
                return  // cleared: a newer message may already be on its way
            } catch APIError.unauthorized {
                library.sessionEnded()
            } catch {
                self.error = error.localizedDescription
            }
            isSending = false
        }
    }

    func clear() {
        task?.cancel()
        speaker.stop()
        items = []
        searchList = nil
        boxes = []
        draft = ""
        error = nil
        isSending = false
    }
}
