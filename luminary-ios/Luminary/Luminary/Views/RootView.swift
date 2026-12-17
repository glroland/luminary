import SwiftUI

/// Splash first, then whichever of settings, sign-in or gallery applies.
struct RootView: View {
    @Environment(AppModel.self) private var model
    @State private var showSplash = true
    private static let splashDuration = Duration.seconds(2)

    var body: some View {
        ZStack {
            Theme.background.ignoresSafeArea()
            content
            if showSplash {
                SplashView().transition(.opacity).zIndex(1)
            }
        }
        .task {
            // The server is asked while the logo is up.
            async let started: Void = model.start()
            try? await Task.sleep(for: Self.splashDuration)
            withAnimation(.easeOut(duration: 0.4)) { showSplash = false }
            await started
        }
    }

    @ViewBuilder private var content: some View {
        switch model.phase {
        case .checking:
            ProgressView("Connecting…")
        case .needsServer:
            NavigationStack { SettingsView(firstRun: true) }
        case .needsLogin:
            LoginView()
        case .ready:
            if let library = model.library {
                LibraryView().environment(library).id(ObjectIdentifier(library))
            }
        case .failed(let message):
            ConnectionFailedView(message: message)
        }
    }
}

private struct ConnectionFailedView: View {
    @Environment(AppModel.self) private var model
    var message: String
    @State private var showSettings = false

    var body: some View {
        ContentUnavailableView {
            Label("Can't reach Luminary", systemImage: "wifi.exclamationmark")
        } description: {
            Text(message)
            Text(model.serverText).font(.footnote.monospaced())
        } actions: {
            Button("Try Again") { Task { await model.start() } }.buttonStyle(.borderedProminent)
            Button("Server Settings") { showSettings = true }
        }
        .sheet(isPresented: $showSettings) {
            NavigationStack { SettingsView() }
        }
    }
}
