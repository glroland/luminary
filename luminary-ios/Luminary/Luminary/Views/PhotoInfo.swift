import MapKit
import SwiftUI

/// What the web's photo pane shows beside the picture.
struct PhotoInfo: View {
    @Environment(LibraryModel.self) private var library
    var photo: Photo
    @State private var faces: [FaceBox]?
    @State private var tags: [PhotoTag]?

    var body: some View {
        List {
            Section {
                if let description = photo.description {
                    Text(description)
                }
                if let date = WallClock.format(photo.createdAt, .dateTime.weekday(.wide).month(.wide).day().year().hour().minute()) {
                    Label(date, systemImage: "calendar")
                }
                if let place = photo.locationName {
                    Label(place, systemImage: "mappin")
                }
                if let width = photo.width, let height = photo.height {
                    Label("\(String(width)) × \(String(height))", systemImage: "aspectratio")
                }
                Label(photo.filename, systemImage: "doc").textSelection(.enabled)
            }
            Section("People and pets") {
                if let faces {
                    let present = people(faces)
                    if present.isEmpty {
                        Text("No one identified in this photo.").foregroundStyle(Theme.muted)
                    }
                    ForEach(present, id: \.0.id) { individual, automatic in
                        HStack {
                            if individual.hasRepresentativeThumbnail == true {
                                RemoteImage(url: library.client.individualThumbnailURL(individual.id))
                                    .frame(width: 32, height: 32)
                                    .clipShape(.circle)
                            }
                            Text(individual.name)
                            Spacer()
                            if automatic {
                                Text("auto-detected").font(.caption2).foregroundStyle(Theme.muted)
                            }
                        }
                    }
                } else {
                    ProgressView()
                }
            }
            Section("Tags") {
                if let tags {
                    if tags.isEmpty { Text("No tags on this photo.").foregroundStyle(Theme.muted) }
                    ForEach(tags) { Text($0.name) }
                } else {
                    ProgressView()
                }
            }
            Section("Location") {
                if let latitude = photo.latitude, let longitude = photo.longitude {
                    let coordinate = CLLocationCoordinate2D(latitude: latitude, longitude: longitude)
                    Map(initialPosition: .region(.init(center: coordinate, latitudinalMeters: 1500, longitudinalMeters: 1500))) {
                        Marker(photo.locationName ?? "Photo", coordinate: coordinate)
                    }
                    .frame(height: 220)
                    .listRowInsets(EdgeInsets())
                } else {
                    Text("No location data.").foregroundStyle(Theme.muted)
                }
            }
        }
        .task {
            async let loadedFaces = library.client.faces(photo.id)
            async let loadedTags = library.client.photoTags(photo.id)
            faces = (try? await loadedFaces) ?? []
            tags = (try? await loadedTags) ?? []
        }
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
