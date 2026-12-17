import AVKit
import SwiftUI

struct PhotoPage: View {
    var photo: Photo
    var showFaces: Bool
    var onTap: () -> Void

    var body: some View {
        if photo.isVideo {
            VideoPage(photo: photo)
        } else {
            StillPage(photo: photo, showFaces: showFaces, onTap: onTap)
        }
    }
}

private struct StillPage: View {
    @Environment(LibraryModel.self) private var library
    var photo: Photo
    var showFaces: Bool
    var onTap: () -> Void

    @State private var image: UIImage?
    @State private var animation: Data?
    @State private var faces: [FaceBox] = []
    @State private var failed = false

    var body: some View {
        ZStack {
            // The thumbnail stands in until the original arrives.
            if let shown = image ?? ImageLoader.shared.cached(library.client.thumbnailURL(photo)) {
                ZoomableImage(image: shown, animation: animation, boxes: showFaces ? overlays : [], onTap: onTap)
            }
            if image == nil {
                if failed {
                    ContentUnavailableView("Couldn't load this photo", systemImage: "exclamationmark.triangle")
                } else {
                    LoadingStatus()
                }
            }
        }
        .task(id: photo.id) {
            guard image == nil else { return }
            do {
                let data = try await library.client.data(from: library.client.originalURL(photo))
                image = await ImageLoader.decode(data, maxPixel: 4096)
                if photo.isAnimated { animation = data }
                failed = image == nil
            } catch {
                failed = !(error is CancellationError)
            }
        }
        .task(id: showFaces) {
            if showFaces { faces = (try? await library.client.faces(photo.id)) ?? [] }
        }
    }

    /// Face boxes as fractions of the picture as shown (after any rotation).
    private var overlays: [ImageBox] {
        guard let width = photo.width, let height = photo.height, width > 0, height > 0 else { return [] }
        let size = CGSize(width: width, height: height)
        return faces.map { face in
            let box = CGRect(x: face.x1, y: face.y1, width: face.x2 - face.x1, height: face.y2 - face.y1)
            let (turned, canvas) = rotatedBox(box, in: size, degrees: photo.rotation ?? 0)
            return ImageBox(
                rect: CGRect(
                    x: turned.minX / canvas.width, y: turned.minY / canvas.height,
                    width: turned.width / canvas.width, height: turned.height / canvas.height),
                label: face.personId.flatMap { id in library.individuals.first { $0.id == id }?.name })
        }
    }
}

/// A spinner and, when the server is still reaching its photo storage, what
/// it's doing.
private struct LoadingStatus: View {
    @Environment(LibraryModel.self) private var library
    @State private var message: String?

    private nonisolated struct Status: Decodable {
        var status: String
        var message: String?
    }

    var body: some View {
        VStack(spacing: 8) {
            ProgressView().controlSize(.large)
            if let message {
                Text(message).font(.footnote).foregroundStyle(.white.opacity(0.8))
            }
        }
        .task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1.5))
                guard let data = try? await library.client.data(from: library.client.url("/backend/status")),
                      let status = try? JSONDecoder().decode(Status.self, from: data) else { continue }
                message = ["connecting", "error"].contains(status.status) ? status.message : nil
            }
        }
    }
}

/// Streams the original as it is, so it plays only if iOS can decode it.
private struct VideoPage: View {
    @Environment(LibraryModel.self) private var library
    var photo: Photo
    @State private var player: AVPlayer?
    @State private var failed = false

    var body: some View {
        ZStack {
            if failed {
                VStack(spacing: 12) {
                    RemoteImage(url: library.client.thumbnailURL(photo), symbol: "video")
                        .aspectRatio(1, contentMode: .fit)
                        .frame(maxWidth: 280)
                    Text("This video format can't be played here. Use Share to save the original.")
                        .multilineTextAlignment(.center)
                        .padding(.horizontal)
                }
            } else if let player {
                VideoPlayer(player: player)
                    // Keeps the player's controls clear of the bars.
                    .padding(.vertical, 90)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task {
            // Play sound even with the ring switch on silent.
            try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .moviePlayback)
            let url = library.client.originalURL(photo)
            let cookies = HTTPCookieStorage.shared.cookies(for: url) ?? []
            let asset = AVURLAsset(url: url, options: [AVURLAssetHTTPCookiesKey: cookies])
            let playable = (try? await asset.load(.isPlayable)) ?? false
            guard !Task.isCancelled else { return }
            if playable {
                player = player ?? AVPlayer(playerItem: AVPlayerItem(asset: asset))
            } else {
                failed = true
            }
        }
        .onDisappear { player?.pause() }
    }
}
