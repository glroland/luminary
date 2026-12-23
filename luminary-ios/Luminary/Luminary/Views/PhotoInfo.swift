import MapKit
import SwiftUI

/// Everything known about a photo: the screen below the picture in the
/// viewer. One column on a phone, two where there's room.
struct PhotoInfo: View {
    @Environment(LibraryModel.self) private var library
    var photo: Photo
    var width: CGFloat
    /// Faces and tags are only asked for once someone is looking.
    var load: Bool
    @State private var faces: [FaceBox]?
    @State private var tags: [PhotoTag]?
    @State private var description: String?

    private var isWide: Bool { width >= 700 }

    var body: some View {
        VStack(alignment: .leading, spacing: 20) {
            header
            if isWide {
                HStack(alignment: .top, spacing: 20) {
                    VStack(alignment: .leading, spacing: 20) { story }
                        .frame(maxWidth: .infinity, alignment: .leading)
                    VStack(alignment: .leading, spacing: 20) { facts }
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                story
                facts
            }
        }
        .frame(maxWidth: 1100, alignment: .leading)
        .frame(maxWidth: .infinity)
        .padding(.horizontal, 20)
        .task(id: load) {
            guard load, faces == nil || tags == nil || description == nil else { return }
            async let loadedPhoto = library.client.photo(photo.id)
            async let loadedFaces = library.client.faces(photo.id)
            async let loadedTags = library.client.photoTags(photo.id)
            faces = (try? await loadedFaces) ?? faces
            tags = (try? await loadedTags) ?? tags
            description = (try? await loadedPhoto)?.description ?? description
        }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(WallClock.format(photo.createdAt, .dateTime.weekday(.wide).month(.wide).day().year()) ?? "Undated")
                .font(.title2.bold())
            if let time = WallClock.format(photo.createdAt, .dateTime.hour().minute()) {
                Text(time).foregroundStyle(.secondary)
            }
            if let place = photo.locationName {
                Label(place, systemImage: "mappin.and.ellipse")
                    .foregroundStyle(Theme.accentText)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.top, 2)
            }
        }
    }

    /// What the picture shows and who is in it.
    @ViewBuilder private var story: some View {
        if let description {
            Text(description)
                .font(.body)
                .lineSpacing(4)
                .textSelection(.enabled)
        }
        let present = people(faces ?? [])
        if !present.isEmpty {
            DetailCard(title: "People & Pets") {
                ScrollView(.horizontal) {
                    HStack(alignment: .top, spacing: 14) {
                        ForEach(present, id: \.0.id) { individual, automatic in
                            person(individual, automatic: automatic)
                        }
                    }
                }
                .scrollIndicators(.hidden)
            }
        }
        if let tags, !tags.isEmpty {
            DetailCard(title: "Tags") {
                Flow(spacing: 8) {
                    ForEach(tags) { tag in
                        Text(tag.name)
                            .font(.subheadline)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 6)
                            .background(.white.opacity(0.12), in: .capsule)
                    }
                }
            }
        }
    }

    /// Where it was taken and the file itself.
    @ViewBuilder private var facts: some View {
        if let latitude = photo.latitude, let longitude = photo.longitude {
            let coordinate = CLLocationCoordinate2D(latitude: latitude, longitude: longitude)
            let name = photo.locationName ?? "Photo"
            Map(initialPosition: .region(.init(center: coordinate, latitudinalMeters: 1500, longitudinalMeters: 1500)),
                // A map that pans would swallow the swipe back up to the photo.
                interactionModes: []) {
                Marker(name, coordinate: coordinate)
            }
            .frame(height: isWide ? 300 : 220)
            .clipShape(.rect(cornerRadius: 16))
            .overlay(alignment: .bottomTrailing) {
                Button("Open in Maps", systemImage: "arrow.up.right.square") {
                    let item = MKMapItem(location: CLLocation(latitude: latitude, longitude: longitude), address: nil)
                    item.name = name
                    item.openInMaps()
                }
                .font(.footnote.weight(.semibold))
                .buttonStyle(.glass)
                .padding(8)
            }
        }
        DetailCard(title: "File") {
            VStack(alignment: .leading, spacing: 8) {
                Label(photo.filename, systemImage: "doc").textSelection(.enabled)
                if let width = photo.width, let height = photo.height {
                    Label("\(String(width)) × \(String(height))", systemImage: "aspectratio")
                }
                if let length = formatDuration(photo.durationSeconds), photo.isVideo {
                    Label(length, systemImage: "video")
                }
            }
            .font(.subheadline)
        }
    }

    private func person(_ individual: Individual, automatic: Bool) -> some View {
        VStack(spacing: 6) {
            Group {
                if individual.hasRepresentativeThumbnail == true {
                    RemoteImage(url: library.client.individualThumbnailURL(individual.id), symbol: "person.fill")
                } else {
                    Image(systemName: individual.kind == "pet" ? "pawprint.fill" : "person.fill")
                        .font(.title2)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .background(.white.opacity(0.12))
                }
            }
            .frame(width: 68, height: 68)
            .clipShape(.circle)
            Text(individual.name).font(.caption).lineLimit(1)
            if automatic {
                Text("auto-detected").font(.caption2).foregroundStyle(.secondary)
            }
        }
        .frame(width: 80)
        .accessibilityElement(children: .combine)
    }

    /// Each individual once, with whether the match was automatic.
    private func people(_ faces: [FaceBox]) -> [(Individual, Bool)] {
        var seen: Set<String> = []
        return faces.compactMap { face in
            guard let id = face.personId, seen.insert(id).inserted,
                  let individual = library.individuals.first(where: { $0.id == id }) else { return nil }
            return (individual, face.tagSource == "auto")
        }
    }
}

private struct DetailCard<Content: View>: View {
    var title: String
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(title).font(.headline)
            content
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.white.opacity(0.08), in: .rect(cornerRadius: 16))
    }
}

/// Lays its views out left to right, wrapping like words.
private struct Flow: Layout {
    var spacing: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let frames = frames(subviews, width: proposal.width ?? .infinity)
        return CGSize(width: proposal.width ?? frames.map(\.maxX).max() ?? 0, height: frames.map(\.maxY).max() ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (subview, frame) in zip(subviews, frames(subviews, width: bounds.width)) {
            subview.place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY),
                          proposal: ProposedViewSize(frame.size))
        }
    }

    private func frames(_ subviews: Subviews, width: CGFloat) -> [CGRect] {
        var origin = CGPoint.zero
        var rowHeight: CGFloat = 0
        return subviews.map { subview in
            let size = subview.sizeThatFits(ProposedViewSize(width: width, height: nil))
            if origin.x > 0, origin.x + size.width > width {
                origin = CGPoint(x: 0, y: origin.y + rowHeight + spacing)
                rowHeight = 0
            }
            let frame = CGRect(origin: origin, size: size)
            origin.x += size.width + spacing
            rowHeight = max(rowHeight, size.height)
            return frame
        }
    }
}
