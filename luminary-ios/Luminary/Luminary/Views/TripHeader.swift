import MapKit
import SwiftUI

/// Above a trip's photos: what and when, and a map of where it went. Picking
/// a stop narrows the gallery to it.
struct TripHeader: View {
    @Environment(LibraryModel.self) private var library
    var trip: Trip
    @State private var showMap = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(trip.name).font(.title3.weight(.semibold)).foregroundStyle(Theme.text)
                    Text(details).font(.footnote).foregroundStyle(Theme.muted)
                }
                Spacer()
                Button(showMap ? "Hide map" : "Show map") { showMap.toggle() }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
            }
            if showMap {
                if let places = library.tripLocations {
                    if places.stops.isEmpty {
                        Text("No location data for this trip.").font(.footnote).foregroundStyle(Theme.muted)
                    } else {
                        TripMap(places: places)
                            .frame(height: 280)
                            .clipShape(.rect(cornerRadius: 12))
                        if places.unlocatedCount > 0 {
                            Text("^[\(places.unlocatedCount) photo](inflect: true) without a location, not on the map.")
                                .font(.footnote).foregroundStyle(Theme.muted)
                        }
                    }
                } else {
                    ProgressView("Loading map…").frame(maxWidth: .infinity)
                }
            }
            if let index = library.selectedStop, let stops = library.tripLocations?.stops, stops.indices.contains(index) {
                HStack {
                    Text("^[\(stops[index].count) photo](inflect: true) at \(stops[index].place ?? "stop \(index + 1)").")
                        .font(.footnote)
                    Spacer()
                    Button("Show the whole trip") { library.selectedStop = nil }.font(.footnote)
                }
            }
        }
        .padding(12)
    }

    private var details: String {
        let count = trip.photoCount ?? 0
        return [
            WallClock.range(trip.startAt, trip.endAt),
            "\(count.formatted()) \(count == 1 ? "photo" : "photos")",
            trip.kind == "outing" ? "Day outing" : "Trip",
        ].filter { !$0.isEmpty }.joined(separator: " · ")
    }
}

private struct TripMap: View {
    @Environment(LibraryModel.self) private var library
    var places: TripLocations

    var body: some View {
        Map(initialPosition: .rect(bounds)) {
            if places.route.count > 1 {
                MapPolyline(coordinates: places.route.filter(places.stops.indices.contains).map { coordinate(places.stops[$0]) })
                    .stroke(Theme.accent, style: StrokeStyle(lineWidth: 3, dash: [6, 8]))
            }
            if let home = places.home {
                Marker("Home – \(home.name)", systemImage: "house.fill", coordinate: .init(latitude: home.latitude, longitude: home.longitude))
                    .tint(.gray)
            }
            ForEach(Array(places.stops.enumerated()), id: \.offset) { index, stop in
                Annotation(stop.place ?? "Stop \(index + 1)", coordinate: coordinate(stop)) {
                    let selected = library.selectedStop == index
                    Button {
                        library.selectedStop = selected ? nil : index
                    } label: {
                        Text("\(index + 1)")
                            .font(.footnote.weight(.bold))
                            .foregroundStyle(.white)
                            .frame(width: 30, height: 30)
                            .background(selected ? Color.orange : Theme.accent, in: .circle)
                            .overlay(Circle().stroke(.white, lineWidth: 2))
                    }
                    .accessibilityLabel("Stop \(index + 1), \(stop.count) photos")
                }
            }
        }
    }

    private func coordinate(_ stop: TripStop) -> CLLocationCoordinate2D {
        .init(latitude: stop.latitude, longitude: stop.longitude)
    }

    /// Every stop, with a margin and a minimum size.
    private var bounds: MKMapRect {
        let rect = places.stops.reduce(MKMapRect.null) {
            $0.union(MKMapRect(origin: MKMapPoint(coordinate($1)), size: MKMapSize(width: 0, height: 0)))
        }
        let pad = max(rect.width, rect.height, 20_000) * 0.2
        return rect.insetBy(dx: -pad, dy: -pad)
    }
}
