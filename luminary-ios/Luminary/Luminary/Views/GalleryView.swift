import SwiftUI

struct GalleryView: View {
    @Environment(LibraryModel.self) private var library
    @Environment(\.horizontalSizeClass) private var sizeClass
    /// Set on a narrow screen, where the filters are behind a button.
    var showFilters: Binding<Bool>?
    @State private var opened: Opened?
    @State private var showChat = false
    @Namespace private var zoom

    private struct Opened: Identifiable {
        var id: String
        var photos: [Photo]
    }

    /// A different list starts from the top; a reload of the same one doesn't.
    private var listIdentity: String { "\(library.filter.hashValue)-\(library.sort.rawValue)" }

    var body: some View {
        @Bindable var library = library
        ScrollView {
            if let message = library.errorMessage {
                errorBanner(message)
            }
            if let trip = library.currentTrip {
                TripHeader(trip: trip).id(trip.id)
            }
            if library.isLoading || library.isLoadingFilter {
                grid { ForEach(0..<24, id: \.self) { _ in Theme.surface2.aspectRatio(1, contentMode: .fit) } }
                    .opacity(0.5)
                    .accessibilityLabel("Loading photos")
            } else if library.visible.isEmpty {
                ContentUnavailableView(
                    library.photos.isEmpty ? "No photos yet" : "No photos here",
                    systemImage: "photo.on.rectangle.angled")
                    .padding(.top, 60)
            } else {
                grid {
                    ForEach(library.sections) { section in
                        Section {
                            ForEach(section.photos) { photo in
                                Button {
                                    opened = Opened(id: photo.id, photos: library.visible)
                                } label: {
                                    PhotoTile(photo: photo)
                                }
                                .buttonStyle(.plain)
                                .matchedTransitionSource(id: photo.id, in: zoom)
                                .accessibilityLabel(photo.filename)
                                .accessibilityIdentifier("tile")
                            }
                        } header: {
                            if let title = section.title { header(title) }
                        }
                    }
                }
            }
        }
        .id(listIdentity)
        .background(Theme.background)
        .refreshable { await library.load() }
        .navigationTitle(library.title)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if let showFilters {
                ToolbarItem(placement: .topBarLeading) {
                    Button("Filters", systemImage: "line.3.horizontal.decrease") { showFilters.wrappedValue = true }
                }
            }
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button("Ask Luminary", systemImage: "mic") { showChat = true }
                if library.filter != .all {
                    Button("Show all images", systemImage: "xmark.circle") { library.select(.all) }
                }
                // A trip keeps its own chronological order.
                if library.currentTrip == nil, !isSearch {
                    Menu("Sort", systemImage: "arrow.up.arrow.down") {
                        Picker("Sort by", selection: $library.sort) {
                            ForEach(GallerySort.allCases) { Text($0.label).tag($0) }
                        }
                    }
                }
            }
        }
        .sheet(isPresented: $showChat) {
            ChatView(photoId: nil, onShowPhotos: {})
                .environment(library)
                .presentationDetents([.medium, .large])
        }
        .fullScreenCover(item: $opened) { opened in
            PhotoViewer(photos: opened.photos, start: opened.id, zoom: zoom)
                .environment(library)
        }
    }

    private var isSearch: Bool {
        if case .search = library.filter { true } else { false }
    }

    private func grid(@ViewBuilder _ content: () -> some View) -> some View {
        LazyVGrid(
            columns: [GridItem(.adaptive(minimum: sizeClass == .regular ? 160 : 108), spacing: 2)],
            spacing: 2, pinnedViews: .sectionHeaders, content: content)
    }

    private func header(_ title: String) -> some View {
        Text(title)
            .font(.subheadline.weight(.semibold))
            .foregroundStyle(Theme.text)
            .lineLimit(1)
            .truncationMode(.head)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(Theme.background.opacity(0.92))
    }

    private func errorBanner(_ message: String) -> some View {
        HStack {
            Label(message, systemImage: "exclamationmark.triangle")
                .font(.footnote)
                .foregroundStyle(Theme.danger)
            Spacer()
            Button("Retry") { Task { await library.load() } }
        }
        .padding(12)
        .background(Theme.surface)
    }
}
