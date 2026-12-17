import SwiftUI
import AuthenticationServices
import CryptoKit

/// Password, or single sign-on when the server uses it.
struct LoginView: View {
    @Environment(AppModel.self) private var model
    @State private var password = ""
    @State private var error: String?
    @State private var busy = false
    @State private var showSettings = false

    var body: some View {
        ScrollView {
            VStack(spacing: 20) {
                LogoView().frame(maxWidth: 360).padding(.top, 60).padding(.bottom, 20)
                if model.session?.methods.contains("oidc") == true {
                    Button("Sign in with SSO", action: signInWithSSO)
                        .buttonStyle(.borderedProminent)
                        .controlSize(.large)
                        .disabled(busy)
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

    /// The server runs the OpenID Connect flow in a system web-auth session and
    /// ends at `luminary://auth?code=...`; the code plus a PKCE verifier only
    /// this app knows is traded for the session cookie.
    private func signInWithSSO() {
        guard let client = model.client, !busy else { return }
        busy = true
        error = nil
        let verifier = Self.randomVerifier()
        let challenge = Self.challenge(for: verifier)
        let url = client.url("/auth/oidc/login", query: [.init(name: "app_challenge", value: challenge)])
        Task {
            defer { busy = false }
            do {
                let callback = try await WebAuth.run(url: url, callbackScheme: "luminary")
                guard let code = URLComponents(url: callback, resolvingAgainstBaseURL: false)?
                    .queryItems?.first(where: { $0.name == "code" })?.value else {
                    throw APIError.server(status: 0, message: "Sign-in did not finish.")
                }
                try await client.redeemAppCode(code, verifier: verifier)
                await model.refreshSession()
            } catch let error as ASWebAuthenticationSessionError where error.code == .canceledLogin {
                // Closed by the user.
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private static func randomVerifier() -> String {
        var bytes = [UInt8](repeating: 0, count: 48)
        _ = SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes)
        return base64URL(Data(bytes))
    }

    private static func challenge(for verifier: String) -> String {
        base64URL(Data(SHA256.hash(data: Data(verifier.utf8))))
    }

    private static func base64URL(_ data: Data) -> String {
        data.base64EncodedString().replacingOccurrences(of: "+", with: "-")
            .replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
    }
}

/// Wraps `ASWebAuthenticationSession` (it must start on the main actor and
/// needs a window to present from).
@MainActor
private enum WebAuth {
    private final class Anchor: NSObject, ASWebAuthenticationPresentationContextProviding {
        func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
            UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
                .flatMap(\.windows).first(where: \.isKeyWindow) ?? ASPresentationAnchor()
        }
    }

    private static var live: (ASWebAuthenticationSession, Anchor)?

    static func run(url: URL, callbackScheme: String) async throws -> URL {
        try await withCheckedThrowingContinuation { continuation in
            let anchor = Anchor()
            let session = ASWebAuthenticationSession(url: url, callbackURLScheme: callbackScheme) { callback, error in
                live = nil
                if let callback { continuation.resume(returning: callback) }
                else { continuation.resume(throwing: error ?? APIError.notLuminary) }
            }
            session.presentationContextProvider = anchor
            live = (session, anchor)
            if !session.start() {
                live = nil
                continuation.resume(throwing: APIError.server(status: 0, message: "Could not open the sign-in page."))
            }
        }
    }
}
