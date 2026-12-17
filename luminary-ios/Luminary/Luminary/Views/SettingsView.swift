import SwiftUI

/// The server address, plus who's signed in and the server's version.
struct SettingsView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    var firstRun = false

    @State private var address = ""
    @State private var error: String?
    @State private var busy = false
    @State private var about: About?
    @FocusState private var focused: Bool

    var body: some View {
        Form {
            if firstRun {
                Section {
                    LogoView().frame(maxWidth: 360).frame(maxWidth: .infinity).padding(.vertical, 24)
                }
                .listRowBackground(Color.clear)
            }
            Section {
                TextField("https://photos.example.com", text: $address)
                    .keyboardType(.URL)
                    .textContentType(.URL)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .focused($focused)
                    .submitLabel(.go)
                    .onSubmit(connect)
                    .accessibilityIdentifier("serverAddress")
                Button(action: connect) {
                    HStack {
                        Text(firstRun ? "Connect" : "Save and Connect")
                        if busy { Spacer(); ProgressView() }
                    }
                }
                .disabled(busy || address.trimmingCharacters(in: .whitespaces).isEmpty)
                if let error {
                    Text(error).foregroundStyle(Theme.danger)
                }
            } header: {
                Text("Luminary Server")
            } footer: {
                Text("The address you open Luminary at in a browser. https:// is assumed; type http:// if your server doesn't use TLS.")
            }

            if !firstRun, let session = model.session, session.signedIn {
                Section("Account") {
                    LabeledContent("Signed in as", value: session.displayName ?? session.role ?? "")
                    Button("Sign Out", role: .destructive) {
                        Task { await model.signOut(); dismiss() }
                    }
                }
            }
            if !firstRun, let about {
                Section("About") {
                    LabeledContent("Server version", value: about.version ?? "Development mode")
                    Text("© \(String(about.year)) Lee Roland. All rights reserved.")
                        .font(.footnote).foregroundStyle(Theme.muted)
                }
            }
        }
        .scrollContentBackground(.hidden)
        .background(Theme.background)
        .navigationTitle(firstRun ? "Welcome" : "Settings")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if !firstRun {
                ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
            }
        }
        .task {
            address = model.serverText
            focused = firstRun
            if !firstRun, model.phase == .ready { about = try? await model.client?.about() }
        }
    }

    private func connect() {
        guard !busy else { return }
        busy = true
        error = nil
        Task {
            defer { busy = false }
            do {
                try await model.connect(to: address)
                if !firstRun { dismiss() }
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}
