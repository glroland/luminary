import SwiftUI

@main struct LuminaryApp: App {
    @State private var model = AppModel()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
                // The night look is the only one.
                .preferredColorScheme(.dark)
                .tint(Theme.accent)
        }
    }
}
