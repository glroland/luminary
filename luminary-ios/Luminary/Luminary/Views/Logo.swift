import SwiftUI

// The lantern and burning wordmark, mirroring the web Logo.jsx: the lantern
// is drawn in logo units, and the fire is the sprite sheet that
// bin/render-logo-flames.py renders (6x10 frames at 20fps).

/// The luminaria alone, in a 72x84 space.
struct Lantern: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        TimelineView(.animation(paused: reduceMotion)) { timeline in
            Canvas { context, size in
                let t = timeline.date.timeIntervalSinceReferenceDate
                let flicker = reduceMotion ? 0 : (1 - cos(t * .pi / 2)) / 2
                context.scaleBy(x: size.width / 72, y: size.width / 72)
                Self.draw(&context, flicker: flicker)
            }
        }
        .aspectRatio(72 / 84, contentMode: .fit)
        .accessibilityHidden(true)
    }

    private static func draw(_ context: inout GraphicsContext, flicker: Double) {
        let centre = CGPoint(x: 36, y: 46)
        let radius = 36 * (1 - 0.06 * flicker)
        let glow = 1 - 0.28 * flicker
        context.fill(
            Path(ellipseIn: CGRect(x: 36 - radius, y: 46 - radius, width: radius * 2, height: radius * 2)),
            with: .radialGradient(
                Gradient(stops: [
                    .init(color: Color(hex: 0xFFC24A, opacity: 0.75 * glow), location: 0),
                    .init(color: Color(hex: 0xFF9D2E, opacity: 0.22 * glow), location: 0.55),
                    .init(color: .clear, location: 1),
                ]), center: centre, startRadius: 0, endRadius: radius))
        context.fill(
            Path(ellipseIn: CGRect(x: 11, y: 70.3, width: 54, height: 6.4)),
            with: .color(Color(hex: 0xFFB347, opacity: 0.4)))

        var side = Path()
        side.addLines([.init(x: 56, y: 22), .init(x: 62, y: 18.5), .init(x: 62, y: 69), .init(x: 56, y: 73)])
        side.closeSubpath()
        context.fill(
            side,
            with: .linearGradient(
                Gradient(colors: [Color(hex: 0xA8500F), Color(hex: 0xD98324)]),
                startPoint: .init(x: 0, y: 18), endPoint: .init(x: 0, y: 73)))

        var face = Path()
        face.move(to: .init(x: 16, y: 22))
        for step in 1...10 {
            face.addLine(to: .init(x: 16 + Double(step) * 4, y: step.isMultiple(of: 2) ? 22 : 17))
        }
        face.addLine(to: .init(x: 56, y: 73))
        face.addLine(to: .init(x: 16, y: 73))
        face.closeSubpath()
        context.fill(
            face,
            with: .radialGradient(
                Gradient(stops: [
                    .init(color: Color(hex: 0xFFFBE0), location: 0),
                    .init(color: Color(hex: 0xFFDC73), location: 0.3),
                    .init(color: Color(hex: 0xF6A534), location: 0.7),
                    .init(color: Color(hex: 0xD9731C), location: 1),
                ]), center: .init(x: 36, y: 62), startRadius: 0, endRadius: 48))

        var crease = Path()
        crease.move(to: .init(x: 36, y: 22))
        crease.addLine(to: .init(x: 36, y: 73))
        context.stroke(crease, with: .color(Color(hex: 0xC9701F, opacity: 0.35)), lineWidth: 0.6)

        let cut = GraphicsContext.Shading.color(Color(hex: 0xFFFDF0))
        var star = Path()
        star.move(to: .init(x: 36, y: 31))
        star.addQuadCurve(to: .init(x: 49, y: 44), control: .init(x: 37.6, y: 42.4))
        star.addQuadCurve(to: .init(x: 36, y: 57), control: .init(x: 37.6, y: 45.6))
        star.addQuadCurve(to: .init(x: 23, y: 44), control: .init(x: 34.4, y: 45.6))
        star.addQuadCurve(to: .init(x: 36, y: 31), control: .init(x: 34.4, y: 42.4))
        context.fill(star, with: cut)
        for (x, y) in [(24.0, 30.0), (48, 30), (24, 61), (48, 61)] {
            context.fill(Path(ellipseIn: CGRect(x: x - 1.7, y: y - 1.7, width: 3.4, height: 3.4)), with: cut)
        }
    }
}

/// The fire's frames, sliced once from the sprite sheet.
private enum Flames {
    static let frames: [Image] = {
        guard let url = Bundle.main.url(forResource: "logo_flames", withExtension: "webp"),
              let sheet = UIImage(contentsOfFile: url.path)?.cgImage else { return [] }
        let (width, height) = (sheet.width / 6, sheet.height / 10)
        return (0..<60).compactMap { index in
            sheet.cropping(to: CGRect(x: index % 6 * width, y: index / 6 * height, width: width, height: height))
                .map { Image(decorative: $0, scale: 1) }
        }
    }()
}

/// The whole mark in the web logo's 320x80 space, scaled to the width given.
struct LogoView: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        GeometryReader { proxy in
            let unit = proxy.size.width / 320
            ZStack(alignment: .topLeading) {
                Lantern()
                    .frame(width: 72 * unit, height: 84 * unit)
                TimelineView(.animation(minimumInterval: 1.0 / 20, paused: reduceMotion)) { timeline in
                    if !Flames.frames.isEmpty {
                        let index = reduceMotion ? 15 : Int(timeline.date.timeIntervalSinceReferenceDate * 20) % 60
                        Flames.frames[index]
                            .resizable()
                            .frame(width: 256 * unit, height: 108 * unit)
                    }
                }
                .offset(x: 72 * unit, y: -24 * unit)
                wordmark(unit: unit)
            }
        }
        .aspectRatio(4, contentMode: .fit)
        .accessibilityElement()
        .accessibilityLabel("Luminary")
    }

    private func wordmark(unit: CGFloat) -> some View {
        let font = UIFont(name: "DancingScript-Bold", size: 55 * unit) ?? .italicSystemFont(ofSize: 55 * unit)
        let natural = ("Luminary" as NSString).size(withAttributes: [.font: font]).width
        return Text("Luminary")
            .font(Font(font))
            .fixedSize()
            .foregroundStyle(
                LinearGradient(colors: [Color(hex: 0xFFF3AE), Color(hex: 0xFF8A1F)], startPoint: .top, endPoint: .bottom))
            .shadow(color: Color(hex: 0x500E00, opacity: 0.95), radius: 2 * unit)
            .scaleEffect(x: 224 * unit / natural, anchor: .leading)
            // Put the baseline at y=62.5, x starting at 88.
            .offset(x: 88 * unit, y: 62.5 * unit - font.ascender)
    }
}

struct SplashView: View {
    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            LogoView()
                .frame(maxWidth: 560)
                .padding(.horizontal, 24)
            VStack {
                Spacer()
                Text("© \(String(Calendar.current.component(.year, from: .now))) Lee Roland. All rights reserved.")
                    .font(.footnote)
                    .foregroundStyle(.white.opacity(0.55))
                    .padding(.bottom, 24)
            }
        }
    }
}
