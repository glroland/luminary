import SwiftUI

/// An image from the server, filling whatever frame it's given.
struct RemoteImage: View {
    @Environment(LibraryModel.self) private var library
    var url: URL
    var symbol = "photo"
    @State private var image: UIImage?
    @State private var failed = false

    var body: some View {
        // The colour takes the frame's size; a filled image would otherwise
        // report its own and spill out of a square tile.
        Theme.surface2
            .overlay {
                if let image = image ?? ImageLoader.shared.cached(url) {
                    Image(uiImage: image).resizable().scaledToFill()
                } else if failed {
                    Image(systemName: symbol).foregroundStyle(Theme.muted)
                }
            }
            .clipped()
            .task(id: url) {
                failed = false
                image = await ImageLoader.shared.image(url, client: library.client)
                failed = image == nil && !Task.isCancelled
            }
    }
}

struct PhotoTile: View {
    @Environment(LibraryModel.self) private var library
    var photo: Photo

    var body: some View {
        RemoteImage(url: library.client.thumbnailURL(photo))
            .aspectRatio(1, contentMode: .fit)
            .overlay(alignment: .bottomTrailing) {
                if photo.isVideo || photo.isAnimated {
                    HStack(spacing: 3) {
                        Image(systemName: "video.fill")
                        if photo.isVideo, let length = formatDuration(photo.durationSeconds) {
                            Text(length).monospacedDigit()
                        }
                    }
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 3)
                    .background(.black.opacity(0.6), in: .capsule)
                    .padding(4)
                }
            }
            .overlay(alignment: .topTrailing) {
                if case .search = library.filter, let score = library.searchScores[photo.id] {
                    Text(score, format: .percent.precision(.fractionLength(0)))
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 3)
                        .background(.black.opacity(0.6), in: .capsule)
                        .padding(4)
                }
            }
            .contentShape(.rect)
    }
}
