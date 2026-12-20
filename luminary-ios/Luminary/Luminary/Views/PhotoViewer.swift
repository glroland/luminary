import SwiftUI

/// One photo at a time, full screen, swiping through the list it was opened from.
struct PhotoViewer: View {
    @Environment(LibraryModel.self) private var library
    @Environment(\.dismiss) private var dismiss
    let photos: [Photo]
    let zoom: Namespace.ID

    @State private var index: Int
    @State private var state: ViewerState
    @State private var showChrome = true
    @State private var showFaces = false
    @State private var shared: SharedFile?
    @State private var preparingShare = false
    @State private var shareError: String?
    @State private var showChat = false
    @State private var closeAfterChat = false

    init(photos: [Photo], start: String, zoom: Namespace.ID) {
        self.photos = photos
        self.zoom = zoom
        let first = photos.firstIndex { $0.id == start } ?? 0
        _index = State(initialValue: first)
        _state = State(initialValue: ViewerState(currentID: photos[first].id))
    }

    private var photo: Photo { photos[index] }
    /// The bars always show over the details.
    private var chromeShown: Bool { showChrome || state.showingDetails }

    var body: some View {
        NavigationStack {
            Pager(count: photos.count, index: $index, version: (showFaces ? 1 : 0) + (showChrome ? 2 : 0)) { page in
                PhotoScreens(photo: photos[page], showFaces: showFaces, state: state, chromeShown: showChrome) {
                    showChrome.toggle()
                }
                .environment(library)
            }
            .ignoresSafeArea()
            .background(Color.black)
            .onChange(of: index) {
                state.currentID = photo.id
            }
            .navigationTitle(WallClock.day(photo.createdAt) ?? (photo.filename as NSString).lastPathComponent)
            .navigationSubtitle("\(index + 1) of \(photos.count)")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar(chromeShown ? .visible : .hidden, for: .navigationBar)
            .statusBarHidden(!chromeShown)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close", systemImage: "xmark") { dismiss() }
                }
                ToolbarItemGroup(placement: .topBarTrailing) {
                    if !photo.isVideo {
                        Button("Faces", systemImage: showFaces ? "person.crop.square.fill" : "person.crop.square") {
                            showFaces.toggle()
                        }
                    }
                    if preparingShare {
                        ProgressView()
                    } else {
                        Button("Share", systemImage: "square.and.arrow.up", action: share)
                    }
                    Button("Ask Luminary", systemImage: "mic") { showChat = true }
                    Button("Info", systemImage: state.showingDetails ? "info.circle.fill" : "info.circle") {
                        state.detailsToggles += 1
                    }
                }
            }
            .sheet(isPresented: $showChat, onDismiss: { if closeAfterChat { dismiss() } }) {
                ChatView(photoId: photo.id) { closeAfterChat = true }
                    .environment(library)
                    .presentationDetents([.medium, .large])
            }
            .sheet(item: $shared) { ShareSheet(url: $0.url) }
            .alert("Couldn't share", isPresented: .constant(shareError != nil)) {
                Button("OK") { shareError = nil }
            } message: {
                Text(shareError ?? "")
            }
        }
        .navigationTransition(.zoom(sourceID: photo.id, in: zoom))
    }

    private func share() {
        preparingShare = true
        let wanted = photo
        Task {
            defer { preparingShare = false }
            do {
                shared = SharedFile(url: try await library.client.download(wanted))
            } catch {
                shareError = error.localizedDescription
            }
        }
    }
}

private struct SharedFile: Identifiable {
    var url: URL
    var id: URL { url }
}

private struct ShareSheet: UIViewControllerRepresentable {
    var url: URL

    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: [url], applicationActivities: nil)
    }

    func updateUIViewController(_ controller: UIActivityViewController, context: Context) {}
}

/// UIPageViewController keeps only the neighbouring pages alive, however long
/// the list is, and stays on its page through a rotation.
private struct Pager<Page: View>: UIViewControllerRepresentable {
    var count: Int
    @Binding var index: Int
    /// Changes when the pages need redrawing.
    var version: Int
    var page: (Int) -> Page

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeUIViewController(context: Context) -> UIPageViewController {
        let controller = UIPageViewController(transitionStyle: .scroll, navigationOrientation: .horizontal,
                                              options: [.interPageSpacing: 16])
        controller.dataSource = context.coordinator
        controller.delegate = context.coordinator
        controller.view.backgroundColor = .black
        controller.setViewControllers([context.coordinator.host(index)], direction: .forward, animated: false)
        return controller
    }

    func updateUIViewController(_ controller: UIPageViewController, context: Context) {
        let coordinator = context.coordinator
        coordinator.parent = self
        guard coordinator.version != version,
              let current = controller.viewControllers?.first as? Host else { return }
        coordinator.version = version
        current.rootView = page(current.index)
        // Drop the cached neighbours so they're rebuilt too.
        controller.dataSource = nil
        controller.dataSource = coordinator
    }

    final class Host: UIHostingController<Page> {
        var index = 0
    }

    final class Coordinator: NSObject, UIPageViewControllerDataSource, UIPageViewControllerDelegate {
        var parent: Pager
        var version: Int

        init(_ parent: Pager) {
            self.parent = parent
            version = parent.version
        }

        func host(_ index: Int) -> Host {
            let host = Host(rootView: parent.page(index))
            host.index = index
            host.view.backgroundColor = .black
            return host
        }

        func pageViewController(_ controller: UIPageViewController, viewControllerBefore current: UIViewController)
            -> UIViewController? {
            guard let current = current as? Host, current.index > 0 else { return nil }
            return host(current.index - 1)
        }

        func pageViewController(_ controller: UIPageViewController, viewControllerAfter current: UIViewController)
            -> UIViewController? {
            guard let current = current as? Host, current.index + 1 < parent.count else { return nil }
            return host(current.index + 1)
        }

        func pageViewController(_ controller: UIPageViewController, didFinishAnimating finished: Bool,
                                previousViewControllers: [UIViewController], transitionCompleted completed: Bool) {
            guard completed, let current = controller.viewControllers?.first as? Host else { return }
            parent.index = current.index
        }
    }
}
