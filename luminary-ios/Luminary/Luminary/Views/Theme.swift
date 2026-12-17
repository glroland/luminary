import SwiftUI

/// The web app's dark tokens (web/src/styles.css).
enum Theme {
    static let background = Color(hex: 0x0B0F17)
    static let surface = Color(hex: 0x131A26)
    static let surface2 = Color(hex: 0x1A2333)
    static let border = Color(hex: 0x263247)
    static let text = Color(hex: 0xE6EDF7)
    static let muted = Color(hex: 0x8FA3BF)
    static let accent = Color(hex: 0x3B82F6)
    static let accentText = Color(hex: 0x7CB4FF)
    static let selected = Color(hex: 0x1C2E4A)
    static let danger = Color(hex: 0xF87171)
}

extension Color {
    nonisolated init(hex: UInt32, opacity: Double = 1) {
        self.init(
            .sRGB, red: Double((hex >> 16) & 0xFF) / 255, green: Double((hex >> 8) & 0xFF) / 255,
            blue: Double(hex & 0xFF) / 255, opacity: opacity)
    }
}
