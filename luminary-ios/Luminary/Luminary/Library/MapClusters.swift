import CoreGraphics

nonisolated struct PhotoCluster: Identifiable, Sendable, Equatable {
    var id: String
    var photoIds: [String]
    var latitude: Double
    var longitude: Double
    var count: Int { photoIds.count }
}

/// Merges photos closer than `cellSize` points at the map's current zoom, so
/// bubbles split apart as the user zooms in.
nonisolated func clusterPhotos(
    _ photos: [Photo], cellSize: CGFloat = 60, project: (Double, Double) -> CGPoint?
) -> [PhotoCluster] {
    var cells: [String: (ids: [String], latitude: Double, longitude: Double)] = [:]
    for photo in photos {
        guard let latitude = photo.latitude, let longitude = photo.longitude,
              let point = project(latitude, longitude) else { continue }
        let key = "\(Int((point.x / cellSize).rounded(.down))):\(Int((point.y / cellSize).rounded(.down)))"
        var cell = cells[key] ?? ([], 0, 0)
        cell.ids.append(photo.id)
        cell.latitude += latitude
        cell.longitude += longitude
        cells[key] = cell
    }
    return cells.map { key, cell in
        PhotoCluster(
            id: key, photoIds: cell.ids,
            latitude: cell.latitude / Double(cell.ids.count), longitude: cell.longitude / Double(cell.ids.count))
    }.sorted { $0.id < $1.id }
}

/// Bubble diameter: area grows with the photo count.
nonisolated func bubbleSize(_ count: Int, max maxCount: Int) -> CGFloat {
    let (small, large) = (30.0, 80.0)
    guard maxCount > 1 else { return small }
    return (small + (large - small) * (Double(count - 1) / Double(maxCount - 1)).squareRoot()).rounded()
}

/// A box drawn on the upright photo (a face), as the box enclosing it after
/// the photo is turned `degrees` clockwise, with the turned canvas's size.
nonisolated func rotatedBox(_ box: CGRect, in size: CGSize, degrees: Int) -> (box: CGRect, canvas: CGSize) {
    let radians = Double(((degrees % 360) + 360) % 360) * .pi / 180
    let (c, s) = (cos(radians), sin(radians))
    let canvas = CGSize(
        width: size.width * abs(c) + size.height * abs(s),
        height: size.width * abs(s) + size.height * abs(c))
    let corners = [
        CGPoint(x: box.minX, y: box.minY), CGPoint(x: box.maxX, y: box.minY),
        CGPoint(x: box.minX, y: box.maxY), CGPoint(x: box.maxX, y: box.maxY),
    ].map { corner in
        let (dx, dy) = (corner.x - size.width / 2, corner.y - size.height / 2)
        return CGPoint(x: canvas.width / 2 + dx * c - dy * s, y: canvas.height / 2 + dx * s + dy * c)
    }
    let xs = corners.map(\.x), ys = corners.map(\.y)
    return (CGRect(x: xs.min()!, y: ys.min()!, width: xs.max()! - xs.min()!, height: ys.max()! - ys.min()!), canvas)
}
