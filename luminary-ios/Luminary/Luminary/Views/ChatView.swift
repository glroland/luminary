import SwiftUI

/// The chat sheet: talk or type, with the photo it was opened on (if any).
struct ChatView: View {
    @Environment(LibraryModel.self) private var library
    @Environment(\.dismiss) private var dismiss
    var photoId: String?
    /// Closes whatever covers the gallery, to show what was found.
    var onShowPhotos: () -> Void

    @State private var recorder = VoiceRecorder()
    @State private var dictated = false
    /// Resets itself even when iOS takes the touch away (a permission prompt).
    @GestureState private var pressing = false
    @State private var pressedAt = Date.now
    @State private var holdStarted = false
    @AppStorage("sendWhenIStopTalking") private var autoSend = false
    @AppStorage(Speaker.preference) private var readAloud = true

    private var chat: ChatModel { library.chat }

    var body: some View {
        NavigationStack {
            messages
                .safeAreaInset(edge: .bottom) { composer }
                .background(Theme.background)
                .navigationTitle(photoId == nil ? "Ask Luminary" : "Ask about this photo")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) {
                        Button("Close", systemImage: "xmark") { dismiss() }
                    }
                    ToolbarItem(placement: .topBarTrailing) {
                        Menu("Options", systemImage: "ellipsis") {
                            Toggle("Read replies aloud", isOn: $readAloud)
                            Toggle("Send when I stop talking", isOn: $autoSend)
                            Button("Clear conversation", systemImage: "trash", role: .destructive) { chat.clear() }
                        }
                    }
                }
        }
        .onChange(of: recorder.transcript) { _, text in
            guard recorder.state != .idle, !text.isEmpty else { return }
            chat.draft = text
        }
        .onChange(of: readAloud) { if !readAloud { chat.speaker.stop() } }
        .onAppear { chat.isShown = true }
        .onDisappear {
            chat.isShown = false
            recorder.cancel()
            chat.speaker.stop()
        }
        .environment(\.openURL, OpenURLAction(handler: open))
    }

    // MARK: Conversation

    private var messages: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 10) {
                if chat.items.isEmpty {
                    Text(photoId == nil
                        ? "Tap or hold the microphone and ask for photos: by what's in them, a name, a place or a date."
                        : "Ask something about this photo, or ask for other photos.")
                        .foregroundStyle(Theme.muted)
                        .multilineTextAlignment(.center)
                        .frame(maxWidth: .infinity)
                        .padding(.top, 24)
                }
                ForEach(Array(chat.items.enumerated()), id: \.offset) { _, item in
                    row(item)
                }
                if chat.isSending { working }
                if !chat.isSending, chat.searchList != nil {
                    Button(chat.turnedUpPhotos == 1 ? "Show 1 photo" : "Show \(chat.turnedUpPhotos) photos") {
                        library.showSearch(chat.searchList ?? [])
                        show()
                    }
                    .buttonStyle(.borderedProminent)
                    .frame(maxWidth: .infinity)
                }
                if let error = chat.error ?? recorder.error {
                    Label(error, systemImage: "exclamationmark.triangle")
                        .font(.footnote)
                        .foregroundStyle(Theme.danger)
                }
            }
            .padding()
        }
        .defaultScrollAnchor(.bottom, for: .sizeChanges)
    }

    /// A bar for a tool that says how far it is, a spinner otherwise.
    @ViewBuilder private var working: some View {
        if let progress = chat.progress {
            if let done = progress.done, let total = progress.total, total > 0 {
                ProgressView(value: Double(done), total: Double(total)) {
                    status("\(progress.label) \(done) of \(total)")
                }
            } else {
                ProgressView { status(progress.label) }.frame(maxWidth: .infinity)
            }
        } else {
            ProgressView().frame(maxWidth: .infinity)
        }
    }

    @ViewBuilder private func row(_ item: ChatItem) -> some View {
        switch item {
        case .user(let text):
            Text(text)
                .padding(10)
                .background(Theme.selected, in: .rect(cornerRadius: 14))
                .frame(maxWidth: .infinity, alignment: .trailing)
        case .assistant(let text):
            Text(markdown(text))
                .textSelection(.enabled)
                .padding(10)
                .background(Theme.surface2, in: .rect(cornerRadius: 14))
                .frame(maxWidth: .infinity, alignment: .leading)
        case .tool(let call):
            Label(call.label, systemImage: call.running ? "magnifyingglass" : "checkmark")
                .font(.footnote)
                .foregroundStyle(Theme.muted)
        case .confirm(let request, let approved):
            VStack(alignment: .leading, spacing: 8) {
                Text(request.question)
                if let approved {
                    Text(approved ? "Run" : "Skipped").font(.footnote).foregroundStyle(Theme.muted)
                } else {
                    HStack {
                        Button("Run") { chat.answer(true, library: library) }
                            .buttonStyle(.borderedProminent)
                        Button("Skip") { chat.answer(false, library: library) }
                            .buttonStyle(.bordered)
                    }
                    .disabled(chat.isSending)
                }
            }
            .padding(10)
            .background(Theme.surface2, in: .rect(cornerRadius: 14))
        }
    }

    private func markdown(_ text: String) -> AttributedString {
        (try? AttributedString(markdown: text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)))
            ?? AttributedString(text)
    }

    /// Replies link to things in the library as luminary:<kind>/<id>. Nothing
    /// else a model writes is opened.
    private func open(_ url: URL) -> OpenURLAction.Result {
        let parts = url.absoluteString.split(separator: ":", maxSplits: 1)
        guard parts.count == 2, parts[0] == "luminary" else { return .discarded }
        let target = parts[1].split(separator: "/").map(String.init)
        guard target.count == 2 else { return .discarded }
        let filter: PhotoFilter? = switch target[0] {
        case "trip": .trip(target[1])
        case "tag": .tag(target[1])
        case "album": .album(target[1])
        case "individual": .individual(target[1])
        default: nil
        }
        guard let filter else { return .discarded }
        library.select(filter)
        show()
        return .handled
    }

    private func show() {
        onShowPhotos()
        dismiss()
    }

    // MARK: Talking and typing

    private var composer: some View {
        @Bindable var chat = library.chat
        return VStack(spacing: 10) {
            if recorder.state == .preparing { status("Getting ready…") }
            if recorder.state == .listening { status(holdStarted ? "Listening. Let go to finish." : "Listening. Tap to finish.") }
            HStack(alignment: .bottom, spacing: 8) {
                TextField("Ask or search…", text: $chat.draft, axis: .vertical)
                    .lineLimit(1...4)
                    .padding(10)
                    .background(Theme.surface2, in: .rect(cornerRadius: 18))
                    .disabled(recorder.state != .idle)
                if chat.speaker.isSpeaking {
                    Button("Stop speaking", systemImage: "speaker.slash.fill") { chat.speaker.stop() }
                        .labelStyle(.iconOnly)
                        .frame(height: 40)
                }
                if chat.isSending {
                    Button("Stop", systemImage: "stop.circle.fill") { chat.stop() }
                        .labelStyle(.iconOnly)
                        .font(.title)
                        .frame(height: 40)
                } else {
                    Button("Send", systemImage: "arrow.up.circle.fill") { send() }
                        .labelStyle(.iconOnly)
                        .font(.title)
                        .frame(height: 40)
                        .disabled(recorder.state != .idle
                            || chat.draft.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
            microphone
        }
        .padding()
        .background(.bar)
    }

    private func status(_ text: String) -> some View {
        Text(text).font(.footnote).foregroundStyle(Theme.muted)
    }

    /// A tap starts and another stops; holding records until let go.
    private var microphone: some View {
        Image(systemName: recorder.state == .listening ? "stop.fill" : "mic.fill")
            .font(.title)
            .foregroundStyle(.white)
            .frame(width: 68, height: 68)
            .background(recorder.state == .listening ? Theme.danger : Theme.accent, in: .circle)
            .opacity(chat.isSending ? 0.4 : 1)
            .gesture(DragGesture(minimumDistance: 0).updating($pressing) { _, pressing, _ in pressing = true })
            .onChange(of: pressing) { _, down in
                if down {
                    pressedAt = .now
                    holdStarted = recorder.state == .idle
                    if holdStarted { startTalking() } else { stopTalking() }
                } else if holdStarted {
                    holdStarted = false
                    // Let go before it was listening: carry on, to be tapped off.
                    if Date.now.timeIntervalSince(pressedAt) > 0.5, recorder.state == .listening { stopTalking() }
                }
            }
            .accessibilityElement()
            .accessibilityLabel(recorder.state == .listening ? "Stop talking" : "Talk")
            .accessibilityAddTraits(.isButton)
            .accessibilityAction { recorder.state == .idle ? startTalking() : stopTalking() }
    }

    private func startTalking() {
        guard !chat.isSending else { return }
        chat.speaker.stop()
        chat.draft = ""
        let hints = library.individuals.map(\.name) + library.albums.map(\.name)
            + library.tags.map(\.name) + library.trips.map(\.name)
        Task { await recorder.start(hints: hints) }
    }

    private func stopTalking() {
        guard recorder.state != .finishing else { return }
        Task {
            let text = await recorder.stop()
            guard !text.isEmpty else { return }
            chat.draft = text
            dictated = true
            if autoSend { send() }
        }
    }

    private func send() {
        chat.send(photoId: photoId, library: library, spoken: dictated)
        dictated = false
    }
}
