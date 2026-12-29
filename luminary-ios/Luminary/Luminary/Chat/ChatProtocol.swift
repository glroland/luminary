import Foundation

// The web chat's wire format and conversation rules (client.js,
// PhotoChat.jsx), as pure functions.

nonisolated struct ChatTurn: Codable, Sendable, Equatable {
    var role: String  // "user" | "assistant"
    var text: String
}

nonisolated struct SearchEntry: Codable, Sendable, Equatable {
    var id: String
    var filename: String
    var score: Double
}

/// Something the model located in the open photo, in original-photo pixels.
nonisolated struct ChatBox: Decodable, Sendable, Equatable {
    var label: String?
    var x1: Double
    var y1: Double
    var x2: Double
    var y2: Double
}

nonisolated struct ChatRequestBody: Encodable, Sendable {
    var message: String
    var history: [ChatTurn]
    var searchList: [SearchEntry]?
    var timezone: String
    /// Ask before a slow tool runs.
    var confirmSlowTools = true
    /// The answer to that question.
    var resume: ChatResume?

    enum CodingKeys: String, CodingKey {
        case message, history, timezone, resume
        case searchList = "search_list"
        case confirmSlowTools = "confirm_slow_tools"
    }
}

nonisolated struct ChatResume: Encodable, Sendable, Equatable {
    var approved: Bool
    var state: String  // the confirm event's, unchanged
}

/// How far a slow tool has got; no total means there's no measure.
nonisolated struct ToolProgress: Sendable, Equatable {
    var label: String
    var done: Int?
    var total: Int?
}

/// The server asking before it runs a slow tool.
nonisolated struct ConfirmRequest: Sendable, Equatable {
    var name: String
    var arguments: [String: String]
    var state: String

    var question: String {
        name == "locate_object"
            ? "Look in this photo for “\(arguments["object"] ?? "")”? This can take a minute or more."
            : "Search what the photos show for “\(arguments["query"] ?? "")”? This can take a minute or more."
    }
}

nonisolated struct ToolCall: Sendable, Equatable {
    var index: Int
    var name: String
    var arguments: [String: String]
    var running: Bool

    /// What the tool is doing, in the user's terms.
    var label: String {
        func value(_ key: String) -> String? {
            let text = arguments[key]?.trimmingCharacters(in: .whitespaces) ?? ""
            return text.isEmpty ? nil : text
        }
        func quoted(_ start: String, _ key: String) -> String {
            value(key).map { "\(start) “\($0)”" } ?? start
        }
        let text: String
        switch name {
        case "search_photos_semantic": text = quoted("Searching for photos of", "query")
        case "search_photos_by_text":
            let path = value("path_only")?.lowercased() == "true"
            text = quoted(path ? "Searching file names for" : "Searching descriptions for", "text")
        case "search_photos_by_individual": text = quoted("Searching for photos of", "name")
        case "search_photos_by_tag": text = quoted("Searching for photos tagged", "name")
        case "search_photos_by_album": text = quoted("Searching the album", "name")
        case "search_photos_by_trip": text = quoted("Searching the trip", "name")
        case "search_photos_by_details": text = "Searching by date, place or type"
        case "get_notes": text = "Reading notes"
        case "search_photos_by_repeated_individual": text = "Searching for repeated tags"
        case "list_individuals": text = "Listing people and pets"
        case "list_tags": text = "Listing tags"
        case "list_albums": text = "Listing albums"
        case "list_trips": text = "Listing trips"
        case "search_list_stats": text = "Checking the search results"
        case "truncate_search_list": text = "Trimming the search results"
        case "locate_object": text = quoted("Looking in the photo for", "object")
        default: text = name
        }
        return switch value("mode") {
        case "filter": text + " (narrowing the results)"
        case "add": text + " (adding to the results)"
        default: text
        }
    }
}

/// One line of the chat response stream.
nonisolated enum ChatEvent: Sendable, Equatable {
    case text(String)
    case tool(ToolCall)
    case boxes([ChatBox])
    case searchResults([SearchEntry])
    case progress(ToolProgress)
    case confirm(ConfirmRequest)

    /// Nil for the server's keepalive blank lines and anything unrecognised.
    static func parse(_ line: String) -> ChatEvent? {
        struct Wire: Decodable {
            struct Tool: Decodable {
                var index: Int
                var name: String
                var arguments: [String: Loose]?
                var status: String
            }
            struct Progress: Decodable {
                var label: String
                var done: Int?
                var total: Int?
            }
            struct Confirm: Decodable {
                var name: String
                var arguments: [String: Loose]?
                var state: String
            }
            var progress: Progress?
            var confirm: Confirm?
            var text: String?
            var tool: Tool?
            var boxes: [ChatBox]?
            var search_results: [SearchEntry]?
        }
        guard let wire = try? JSONDecoder().decode(Wire.self, from: Data(line.utf8)) else { return nil }
        if let text = wire.text { return .text(text) }
        if let tool = wire.tool {
            return .tool(ToolCall(
                index: tool.index, name: tool.name,
                arguments: (tool.arguments ?? [:]).compactMapValues(\.string),
                running: tool.status == "running"))
        }
        if let boxes = wire.boxes { return .boxes(boxes) }
        if let results = wire.search_results { return .searchResults(results) }
        if let progress = wire.progress {
            return .progress(ToolProgress(label: progress.label, done: progress.done, total: progress.total))
        }
        if let confirm = wire.confirm {
            return .confirm(ConfirmRequest(
                name: confirm.name, arguments: (confirm.arguments ?? [:]).compactMapValues(\.string),
                state: confirm.state))
        }
        return nil
    }
}

/// A tool argument of whatever type the model chose.
private nonisolated struct Loose: Decodable {
    var string: String?

    init(from decoder: any Decoder) throws {
        let value = try decoder.singleValueContainer()
        if let text = try? value.decode(String.self) {
            string = text
        } else if let flag = try? value.decode(Bool.self) {
            string = String(flag)
        } else if let number = try? value.decode(Double.self) {
            string = String(number)
        }
    }
}

/// What the chat window lists, oldest first.
nonisolated enum ChatItem: Sendable, Equatable {
    case user(String)
    case assistant(String)
    case tool(ToolCall)
    /// `approved` is nil while the question is waiting.
    case confirm(ConfirmRequest, approved: Bool?)
}

/// Text grows the reply at the end of the list, or starts one after anything
/// else; a finished tool call updates its running row.
nonisolated func apply(_ event: ChatEvent, to items: inout [ChatItem]) {
    switch event {
    case .text(let piece):
        if case .assistant(let text) = items.last {
            items[items.count - 1] = .assistant(text + piece)
        } else {
            items.append(.assistant(piece))
        }
    case .tool(let call):
        let running = items.lastIndex {
            if case .tool(let other) = $0 { other.index == call.index && other.running } else { false }
        }
        if let running { items[running] = .tool(call) } else { items.append(.tool(call)) }
    case .confirm(let request):
        items.append(.confirm(request, approved: nil))
    case .boxes, .searchResults, .progress:
        break
    }
}

/// The conversation as the API takes it: tool rows and confirmations are
/// display-only, a reply a tool call split in two goes back as one message, and
/// a question that was never answered gets a placeholder, so turns alternate.
nonisolated func history(of items: [ChatItem]) -> [ChatTurn] {
    var turns: [ChatTurn] = []
    for item in items {
        switch item {
        case .user(let text):
            if turns.last?.role == "user" { turns.append(unanswered) }
            turns.append(ChatTurn(role: "user", text: text))
        case .assistant(let text):
            if turns.last?.role == "assistant" {
                turns[turns.count - 1].text += "\n" + text
            } else {
                turns.append(ChatTurn(role: "assistant", text: text))
            }
        case .tool, .confirm: break
        }
    }
    if turns.last?.role == "user" { turns.append(unanswered) }
    return turns
}

private nonisolated let unanswered = ChatTurn(role: "assistant", text: "(Not answered.)")

/// A reply without its Markdown, for reading aloud.
nonisolated func speakable(_ markdown: String) -> String {
    markdown
        .replacing(/\[([^\]]*)\]\([^)]*\)/) { String($0.output.1) }
        .replacing(/(?m)^\s*(?:[-*•]|#+)\s+/, with: "")
        .replacing(/[*`]/, with: "")
        .trimmingCharacters(in: .whitespacesAndNewlines)
}
