import ImageIO
import UIKit

/// Fetches and decodes images off the main thread. Thumbnails are kept decoded
/// in memory; their bytes are also kept by URLCache, which the server's
/// cache headers drive.
final class ImageLoader {
    static let shared = ImageLoader()

    private let cache = NSCache<NSURL, UIImage>()
    private var inFlight: [URL: Task<UIImage?, Never>] = [:]

    private init() {
        cache.totalCostLimit = 200 * 1024 * 1024
        URLCache.shared = URLCache(memoryCapacity: 32 * 1024 * 1024, diskCapacity: 1024 * 1024 * 1024)
    }

    func cached(_ url: URL) -> UIImage? { cache.object(forKey: url as NSURL) }

    func image(_ url: URL, client: APIClient) async -> UIImage? {
        if let image = cached(url) { return image }
        if let task = inFlight[url] { return await task.value }
        let task = Task { () -> UIImage? in
            guard let data = try? await client.data(from: url) else { return nil }
            return await Self.decode(data, maxPixel: 1024)
        }
        inFlight[url] = task
        let image = await task.value
        inFlight[url] = nil
        if let image {
            let pixels = image.size.width * image.size.height * image.scale * image.scale
            cache.setObject(image, forKey: url as NSURL, cost: Int(pixels * 4))
        }
        return image
    }

    /// Forget everything, so nothing from one server or sign-in outlives it.
    func clear() {
        cache.removeAllObjects()
        URLCache.shared.removeAllCachedResponses()
        try? FileManager.default.removeItem(at: FileManager.default.temporaryDirectory.appending(path: "share"))
    }

    /// Decodes at no more than `maxPixel` on the long side, upright (EXIF
    /// orientation applied), so a 50-megapixel original doesn't fill memory.
    @concurrent
    nonisolated static func decode(_ data: Data, maxPixel: Int) async -> UIImage? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceShouldCacheImmediately: true,
            kCGImageSourceThumbnailMaxPixelSize: maxPixel,
        ]
        guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return nil }
        return UIImage(cgImage: image)
    }
}
