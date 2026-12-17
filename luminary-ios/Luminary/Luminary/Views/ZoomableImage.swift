import ImageIO
import SwiftUI

struct ImageBox: Equatable {
    /// Fractions of the image's width and height.
    var rect: CGRect
    var label: String?
}

/// Pinch and double-tap to zoom. A UIScrollView, so that at 1x a sideways
/// drag still pages and a downward one still dismisses.
struct ZoomableImage: UIViewRepresentable {
    var image: UIImage
    /// An animated GIF/WebP/APNG's bytes; played over `image`.
    var animation: Data?
    var boxes: [ImageBox]
    var onTap: () -> Void

    func makeUIView(context: Context) -> ZoomView { ZoomView() }

    func updateUIView(_ view: ZoomView, context: Context) {
        view.onTap = onTap
        view.show(image)
        view.play(animation)
        view.show(boxes)
    }

    static func dismantleUIView(_ view: ZoomView, coordinator: ()) { view.stop() }
}

final class ZoomView: UIScrollView, UIScrollViewDelegate {
    var onTap: () -> Void = {}
    private let imageView = UIImageView()
    private var boxes: [ImageBox] = []
    private var boxViews: [UIView] = []
    private var laidOut = CGSize.zero
    private var animating: Data?
    /// Bumped to end a running animation.
    private var generation = 0

    init() {
        super.init(frame: .zero)
        delegate = self
        maximumZoomScale = 6
        showsHorizontalScrollIndicator = false
        showsVerticalScrollIndicator = false
        contentInsetAdjustmentBehavior = .never
        imageView.contentMode = .scaleAspectFit
        addSubview(imageView)
        let double = UITapGestureRecognizer(target: self, action: #selector(doubleTapped))
        double.numberOfTapsRequired = 2
        addGestureRecognizer(double)
        let single = UITapGestureRecognizer(target: self, action: #selector(tapped))
        single.require(toFail: double)
        addGestureRecognizer(single)
        isAccessibilityElement = true
        accessibilityIdentifier = "fullPhoto"
        accessibilityTraits = .image
    }

    @available(*, unavailable) required init?(coder: NSCoder) { fatalError() }

    func show(_ image: UIImage) {
        guard animating == nil, imageView.image !== image else { return }
        imageView.image = image
        laidOut = .zero
        setNeedsLayout()
    }

    func play(_ data: Data?) {
        guard let data, data != animating else { return }
        animating = data
        generation += 1
        let mine = generation
        // ImageIO times the frames and calls back on the main run loop.
        CGAnimateImageDataWithBlock(data as CFData, nil) { [weak self] _, frame, stop in
            MainActor.assumeIsolated {
                guard let self, self.generation == mine else {
                    stop.pointee = true
                    return
                }
                self.imageView.image = UIImage(cgImage: frame)
            }
        }
    }

    func stop() { generation += 1 }

    func show(_ newBoxes: [ImageBox]) {
        guard newBoxes != boxes else { return }
        boxes = newBoxes
        boxViews.forEach { $0.removeFromSuperview() }
        boxViews = boxes.map { box in
            let view = UIView()
            view.layer.borderColor = (box.label == nil ? UIColor.systemYellow : .systemGreen).cgColor
            if let text = box.label {
                let label = UILabel()
                label.text = " \(text) "
                label.font = .preferredFont(forTextStyle: .caption1)
                label.textColor = .white
                label.backgroundColor = UIColor.black.withAlphaComponent(0.7)
                label.sizeToFit()
                view.addSubview(label)
            }
            imageView.addSubview(view)
            return view
        }
        placeBoxes()
    }

    override func layoutSubviews() {
        super.layoutSubviews()
        guard bounds.size != laidOut, let image = imageView.image, image.size.width > 0, bounds.width > 0 else {
            centre()
            return
        }
        laidOut = bounds.size
        zoomScale = 1
        let scale = min(bounds.width / image.size.width, bounds.height / image.size.height)
        imageView.frame = CGRect(x: 0, y: 0, width: image.size.width * scale, height: image.size.height * scale)
        contentSize = imageView.frame.size
        placeBoxes()
        centre()
    }

    private func centre() {
        let x = max(0, (bounds.width - contentSize.width) / 2)
        let y = max(0, (bounds.height - contentSize.height) / 2)
        contentInset = UIEdgeInsets(top: y, left: x, bottom: y, right: x)
    }

    private func placeBoxes() {
        // Borders and names keep their on-screen size however far in we are.
        let size = imageView.bounds.size
        let inverse = 1 / max(zoomScale, 1)
        for (view, box) in zip(boxViews, boxes) {
            view.frame = CGRect(
                x: box.rect.minX * size.width, y: box.rect.minY * size.height,
                width: box.rect.width * size.width, height: box.rect.height * size.height)
            view.layer.borderWidth = 2 * inverse
            if let label = view.subviews.first {
                label.transform = CGAffineTransform(scaleX: inverse, y: inverse)
                label.frame.origin = CGPoint(x: 0, y: -label.frame.height)
            }
        }
    }

    func viewForZooming(in scrollView: UIScrollView) -> UIView? { imageView }

    func scrollViewDidZoom(_ scrollView: UIScrollView) {
        centre()
        placeBoxes()
    }

    @objc private func tapped() { onTap() }

    @objc private func doubleTapped(_ recognizer: UITapGestureRecognizer) {
        if zoomScale > 1 {
            setZoomScale(1, animated: true)
        } else {
            let point = recognizer.location(in: imageView)
            let size = CGSize(width: bounds.width / 2.5, height: bounds.height / 2.5)
            zoom(to: CGRect(x: point.x - size.width / 2, y: point.y - size.height / 2,
                            width: size.width, height: size.height), animated: true)
        }
    }
}
