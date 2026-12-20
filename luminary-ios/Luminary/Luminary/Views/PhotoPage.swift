import AVKit
import SwiftUI

/// What the viewer and its pages share.
@Observable
final class ViewerState {
    var currentID: String
    /// The current page has been swiped up to its details.
    var showingDetails = false
    /// Bumped to move the current page between the photo and its details.
    var detailsToggles = 0

    init(currentID: String) { self.currentID = currentID }
}

/// One photo's two screens, one above the other: the picture, and everything
/// known about it.
struct PhotoScreens: View {
    @Environment(LibraryModel.self) private var library
    var photo: Photo
    var showFaces: Bool
    var state: ViewerState
    var chromeShown: Bool
    var onTap: () -> Void

    @State private var position = ScrollPosition(edge: .top)
    @State private var offset: CGFloat = 0

    private var isCurrent: Bool { state.currentID == photo.id }

    var body: some View {
        GeometryReader { safe in
            let insets = safe.safeAreaInsets
            GeometryReader { full in
                let page = full.size.height
                ScrollView {
                    VStack(spacing: 0) {
                        PhotoPage(photo: photo, showFaces: showFaces, onTap: onTap)
                            .frame(width: full.size.width, height: page)
                            .overlay(alignment: .bottom) {
                                if chromeShown && !photo.isVideo { caption(bottom: insets.bottom) }
                            }
                        PhotoInfo(photo: photo, width: full.size.width, load: offset > 0)
                            .padding(.top, insets.top + 16)
                            .padding(.bottom, insets.bottom + 24)
                            .frame(minHeight: page, alignment: .top)
                            .background { backdrop }
                    }
                }
                .scrollIndicators(.hidden)
                .scrollPosition($position)
                .scrollTargetBehavior(SnapToDetails(page: page))
                .onScrollGeometryChange(for: CGFloat.self) { $0.contentOffset.y + $0.contentInsets.top } action: { _, y in
                    offset = y
                    if isCurrent { state.showingDetails = y > page / 2 }
                }
                .onChange(of: state.detailsToggles) {
                    guard isCurrent else { return }
                    withAnimation(.snappy) { position.scrollTo(y: offset > page / 2 ? 0 : page) }
                }
                // The other pages stay on the same screen as the current one,
                // so a sideways swipe from the details lands on details.
                .onAppear { follow(page) }
                .onChange(of: isCurrent) { follow(page) }
                .onChange(of: state.showingDetails) { follow(page) }
            }
            .ignoresSafeArea()
        }
        .background(Color.black)
    }

    private func follow(_ page: CGFloat) {
        guard !isCurrent else { return }
        position.scrollTo(y: state.showingDetails ? page : 0)
    }

    private func caption(bottom: CGFloat) -> some View {
        VStack(spacing: 2) {
            if let place = photo.locationName {
                Text(place).font(.subheadline.weight(.semibold)).lineLimit(1)
            }
            if let date = WallClock.format(photo.createdAt, .dateTime.month(.wide).day().year().hour().minute()) {
                Text(date).font(.caption).opacity(0.85)
            }
            Image(systemName: "chevron.compact.up").font(.title2).opacity(0.7).padding(.top, 4)
        }
        .foregroundStyle(.white)
        .frame(maxWidth: .infinity)
        .padding(.horizontal, 24)
        .padding(.top, 40)
        .padding(.bottom, bottom + 4)
        .background(LinearGradient(colors: [.clear, .black.opacity(0.6)], startPoint: .top, endPoint: .bottom))
        .allowsHitTesting(false)
    }

    /// The picture, blurred and dimmed, so the details still belong to it.
    private var backdrop: some View {
        RemoteImage(url: library.client.thumbnailURL(photo))
            .blur(radius: 60, opaque: true)
            .overlay(.black.opacity(0.65))
            .clipped()
    }
}

/// Between the picture and the details the scroll settles on one or the other;
/// within the details it scrolls freely.
private struct SnapToDetails: ScrollTargetBehavior {
    var page: CGFloat

    func updateTarget(_ target: inout ScrollTarget, context: TargetContext) {
        guard target.rect.minY < page else { return }
        if context.originalTarget.rect.minY > page + 1 {
            // A fling up from far down stops at the top of the details.
            target.rect.origin.y = page
        } else if context.velocity.dy != 0 {
            target.rect.origin.y = context.velocity.dy > 0 ? page : 0
        } else {
            target.rect.origin.y = target.rect.minY > page / 2 ? page : 0
        }
    }
}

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
                ZoomableImage(image: shown, animation: animation, boxes: (showFaces ? overlays : []) + located, onTap: onTap)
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
            overlay(
                CGRect(x: face.x1, y: face.y1, width: face.x2 - face.x1, height: face.y2 - face.y1), in: size,
                label: face.personId.flatMap { id in library.individuals.first { $0.id == id }?.name })
        }
    }

    /// What the chat located in this photo.
    private var located: [ImageBox] {
        guard library.chat.boxesPhotoId == photo.id,
              let width = photo.width, let height = photo.height, width > 0, height > 0 else { return [] }
        return library.chat.boxes.map { found in
            overlay(
                CGRect(x: found.x1, y: found.y1, width: found.x2 - found.x1, height: found.y2 - found.y1),
                in: CGSize(width: width, height: height), label: found.label)
        }
    }

    private func overlay(_ box: CGRect, in size: CGSize, label: String?) -> ImageBox {
        let (turned, canvas) = rotatedBox(box, in: size, degrees: photo.rotation ?? 0)
        return ImageBox(
            rect: CGRect(
                x: turned.minX / canvas.width, y: turned.minY / canvas.height,
                width: turned.width / canvas.width, height: turned.height / canvas.height),
            label: label)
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
