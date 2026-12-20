import AVFoundation
import Observation
import Speech

/// Push to talk: the microphone, transcribed on the device. The audio is never
/// stored or sent anywhere.
@Observable
final class VoiceRecorder {
    enum State: Equatable {
        case idle
        /// Permission, and the first time the language's model download.
        case preparing
        case listening
        case finishing
    }

    private(set) var state: State = .idle
    private(set) var transcript = ""
    var error: String?

    private var engine: AVAudioEngine?
    private var analyzer: SpeechAnalyzer?
    private var input: AsyncStream<AnalyzerInput>.Continuation?
    private var results: Task<Void, Never>?
    /// Bumped by stop and cancel, so a slow start knows it's no longer wanted.
    private var generation = 0

    /// `hints`: names likely to be said (people, pets, albums, places).
    func start(hints: [String]) async {
        guard state == .idle else { return }
        generation += 1
        let mine = generation
        state = .preparing
        error = nil
        transcript = ""
        do {
            guard await AVAudioApplication.requestRecordPermission() else {
                throw Failure("Allow Luminary to use the microphone in Settings.")
            }
            let module = try await Self.transcriber()
            if let request = try await AssetInventory.assetInstallationRequest(supporting: [module.module]) {
                try await request.downloadAndInstall()
            }
            let analyzer = SpeechAnalyzer(modules: [module.module])
            let context = AnalysisContext()
            context.contextualStrings[.general] = hints
            try await analyzer.setContext(context)
            let converter = try await AnalyzerInputConverter.converter(compatibleWith: [module.module])
            guard mine == generation else { return }

            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.record, mode: .measurement, options: .duckOthers)
            try session.setActive(true)

            let (stream, continuation) = AsyncStream.makeStream(of: AnalyzerInput.self)
            let engine = AVAudioEngine()
            try Self.tap(engine, converter: converter, into: continuation)
            self.engine = engine
            self.analyzer = analyzer
            input = continuation
            results = Task { [weak self] in
                do {
                    try await module.read { self?.transcript = $0 }
                } catch is CancellationError {
                } catch {
                    self?.error = error.localizedDescription
                }
            }
            try await analyzer.start(inputSequence: stream)
            engine.prepare()
            try engine.start()
            guard mine == generation else { return }
            state = .listening
        } catch {
            guard mine == generation else { return }
            self.error = error.localizedDescription
            teardown()
        }
    }

    /// Ends the recording and returns everything that was said.
    func stop() async -> String {
        guard state == .listening else {
            cancel()
            return ""
        }
        state = .finishing
        stopAudio()
        do {
            try await analyzer?.finalizeAndFinishThroughEndOfInput()
            await results?.value
        } catch {
            self.error = error.localizedDescription
        }
        let text = transcript.trimmingCharacters(in: .whitespacesAndNewlines)
        teardown()
        return text
    }

    func cancel() {
        generation += 1
        let analyzer = analyzer
        teardown()
        Task { await analyzer?.cancelAndFinishNow() }
    }

    private func stopAudio() {
        engine?.inputNode.removeTap(onBus: 0)
        engine?.stop()
        engine = nil
        input?.finish()
        input = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    private func teardown() {
        if engine != nil { stopAudio() }
        results?.cancel()
        results = nil
        analyzer = nil
        state = .idle
    }

    /// The tap is called on an audio thread, so it must not belong to the main actor.
    private nonisolated static func tap(
        _ engine: AVAudioEngine, converter: AnalyzerInputConverter,
        into input: AsyncStream<AnalyzerInput>.Continuation
    ) throws {
        let node = engine.inputNode
        let format = node.outputFormat(forBus: 0)
        guard format.sampleRate > 0, format.channelCount > 0 else { throw Failure("No microphone is available.") }
        nonisolated(unsafe) let converter = converter
        node.installTap(onBus: 0, bufferSize: 4096, format: format) { @Sendable buffer, time in
            guard let converted = try? converter.convert(buffer, at: time) else { return }
            converted.forEach { input.yield($0) }
        }
    }

    private struct Module {
        var module: any SpeechModule
        /// Reports the whole transcript so far each time it changes.
        var read: (@escaping (String) -> Void) async throws -> Void
    }

    /// The newer model where the device and language have it, else dictation's.
    private static func transcriber() async throws -> Module {
        if SpeechTranscriber.isAvailable,
           let locale = await SpeechTranscriber.supportedLocale(equivalentTo: .current) {
            let transcriber = SpeechTranscriber(locale: locale, preset: .progressiveTranscription)
            return Module(module: transcriber) { report in
                var settled = ""
                for try await result in transcriber.results {
                    let piece = String(result.text.characters)
                    report(settled + piece)
                    if result.isFinal { settled += piece }
                }
            }
        }
        if let locale = await DictationTranscriber.supportedLocale(equivalentTo: .current) {
            let transcriber = DictationTranscriber(locale: locale, preset: .progressiveShortDictation)
            return Module(module: transcriber) { report in
                var settled = ""
                for try await result in transcriber.results {
                    let piece = String(result.text.characters)
                    report(settled + piece)
                    if result.isFinal { settled += piece }
                }
            }
        }
        throw Failure("Speech recognition isn't available for your language on this device.")
    }

    private nonisolated struct Failure: LocalizedError {
        var errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }
}
