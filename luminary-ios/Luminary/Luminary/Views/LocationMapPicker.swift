import MapKit
import SwiftUI

/// Choose photos by where they were taken: tap bubbles (bigger = more photos).
struct LocationMapPicker: View {
    @Environment(LibraryModel.self) private var library
    @Environment(\.dismiss) private var dismiss
    var initial: Set<String>
    var onApply: (Set<String>) -> Void

    @State private var selected: Set<String> = []
    @State private var clusters: [PhotoCluster] = []
    @State private var position: MapCameraPosition = .automatic

    var body: some View {
        NavigationStack {
            MapReader { proxy in
                Map(position: $position) {
                    let largest = clusters.map(\.count).max() ?? 1
                    ForEach(clusters) { cluster in
                        Annotation("", coordinate: .init(latitude: cluster.latitude, longitude: cluster.longitude)) {
                            bubble(cluster, largest: largest)
                        }
                    }
                }
                // Bubbles merge and split with the zoom, so regroup after each move.
                .onMapCameraChange(frequency: .onEnd) { _ in regroup(proxy) }
            }
            .navigationTitle("\(selected.count.formatted()) selected")
            .navigationBarTitleDisplayMode(.inline)
            .toolbarBackground(.visible, for: .navigationBar)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .bottomBar) {
                    Button("Clear selection") { selected = [] }.disabled(selected.isEmpty)
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Show Photos") {
                        dismiss()
                        onApply(selected)
                    }
                    .disabled(selected.isEmpty)
                }
            }
        }
        .onAppear {
            selected = initial
            position = .rect(bounds)
        }
    }

    /// Every located photo, with room for the bubbles at the edges.
    private var bounds: MKMapRect {
        let rect = library.photos.reduce(MKMapRect.null) { rect, photo in
            guard let latitude = photo.latitude, let longitude = photo.longitude else { return rect }
            let point = MKMapPoint(CLLocationCoordinate2D(latitude: latitude, longitude: longitude))
            return rect.union(MKMapRect(origin: point, size: MKMapSize(width: 0, height: 0)))
        }
        guard !rect.isNull else { return .world }
        let pad = max(rect.width, rect.height, 20_000) * 0.25
        return rect.insetBy(dx: -pad, dy: -pad)
    }

    private func regroup(_ proxy: MapProxy) {
        clusters = clusterPhotos(library.photos) { latitude, longitude in
            proxy.convert(CLLocationCoordinate2D(latitude: latitude, longitude: longitude), to: .local)
        }
    }

    private func bubble(_ cluster: PhotoCluster, largest: Int) -> some View {
        let size = bubbleSize(cluster.count, max: largest)
        let isSelected = cluster.photoIds.allSatisfy(selected.contains)
        return Button {
            if isSelected {
                selected.subtract(cluster.photoIds)
            } else {
                selected.formUnion(cluster.photoIds)
            }
        } label: {
            Text(cluster.count.formatted())
                .font(.footnote.weight(.bold))
                .foregroundStyle(.white)
                .frame(width: size, height: size)
                .background((isSelected ? Color.orange : Theme.accent).opacity(0.85), in: .circle)
                .overlay(Circle().stroke(.white, lineWidth: 2))
        }
        .accessibilityLabel("\(cluster.count) photos")
        .accessibilityAddTraits(isSelected ? .isSelected : [])
    }
}
