import SwiftUI
import WebKit

/// Password, or single sign-on when the server uses it.
struct LoginView: View {
    @Environment(AppModel.self) private var model
    @State private var password = ""
    @State private var error: String?
    @State private var busy = false
    @State private var showSSO = false
    @State private var showSettings = false

    var body: some View {
        ScrollView {
            VStack(spacing: 20) {
                LogoView().frame(maxWidth: 360).padding(.top, 60).padding(.bottom, 20)
                if model.session?.methods.contains("oidc") == true {
                    Button("Sign in with SSO") { showSSO = true }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.large)
                } else {
                    SecureField("Password", text: $password)
                        .textContentType(.password)
                        .submitLabel(.go)
                        .onSubmit(signIn)
                        .padding(14)
                        .background(Theme.surface2, in: .rect(cornerRadius: 10))
                        .accessibilityIdentifier("password")
                    Button(action: signIn) {
                        Text("Sign In").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .disabled(password.isEmpty || busy)
                }
                if let error {
                    Text(error).foregroundStyle(Theme.danger).multilineTextAlignment(.center)
                }
                Button("Server Settings") { showSettings = true }
                    .font(.footnote)
                    .padding(.top, 8)
            }
            .frame(maxWidth: 420)
            .padding(.horizontal, 24)
            .frame(maxWidth: .infinity)
        }
        .scrollBounceBehavior(.basedOnSize)
        .sheet(isPresented: $showSettings) {
            NavigationStack { SettingsView() }
        }
        .sheet(isPresented: $showSSO) {
            if let client = model.client {
                SSOView(client: client) {
                    showSSO = false
                    Task { await model.refreshSession() }
                }
            }
        }
    }

    private func signIn() {
        guard !password.isEmpty, !busy else { return }
        busy = true
        error = nil
        Task {
            defer { busy = false }
            do {
                try await model.login(password: password)
                password = ""
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

/// The server runs the whole OpenID Connect flow and ends by setting its
/// session cookie. It happens in a web view so that cookie can be copied to
/// the app's own storage.
private struct SSOView: View {
    let client: APIClient
    let onSignedIn: () -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            SSOWebView(client: client, onSignedIn: onSignedIn)
                .ignoresSafeArea(edges: .bottom)
                .navigationTitle("Sign In")
                .navigationBarTitleDisplayMode(.inline)
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                }
        }
    }
}

private struct SSOWebView: UIViewRepresentable {
    let client: APIClient
    let onSignedIn: () -> Void

    func makeCoordinator() -> Coordinator { Coordinator(client: client, onSignedIn: onSignedIn) }

    func makeUIView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .default()
        let view = WKWebView(frame: .zero, configuration: configuration)
        view.navigationDelegate = context.coordinator
        let home = client.base.path.isEmpty ? "/" : client.base.path + "/"
        view.load(URLRequest(url: client.url("/auth/oidc/login", query: [.init(name: "return_to", value: home)])))
        return view
    }

    func updateUIView(_ view: WKWebView, context: Context) {}

    final class Coordinator: NSObject, WKNavigationDelegate {
        private let client: APIClient
        private let onSignedIn: () -> Void
        private var finished = false

        init(client: APIClient, onSignedIn: @escaping () -> Void) {
            self.client = client
            self.onSignedIn = onSignedIn
        }

        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) { check(webView) }
        func webView(_ webView: WKWebView, didCommit navigation: WKNavigation!) { check(webView) }

        private func check(_ webView: WKWebView) {
            guard webView.url?.host() == client.base.host() else { return }
            webView.configuration.websiteDataStore.httpCookieStore.getAllCookies { [weak self] cookies in
                guard let self, !finished,
                      let cookie = cookies.first(where: {
                          $0.name == "luminary_session" && $0.domain == self.client.base.host()
                      }) else { return }
                finished = true
                HTTPCookieStorage.shared.setCookie(cookie)
                onSignedIn()
            }
        }
    }
}
