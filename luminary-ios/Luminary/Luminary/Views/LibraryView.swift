import SwiftUI

/// The gallery with its filters: a sidebar on a wide screen, a sheet on a
/// narrow one.
struct LibraryView: View {
    @Environment(LibraryModel.self) private var library
    @Environment(\.horizontalSizeClass) private var sizeClass
    @State private var showFilters = false

    var body: some View {
        Group {
            if sizeClass == .regular {
                NavigationSplitView {
                    FilterList()
                        .navigationSplitViewColumnWidth(min: 260, ideal: 300, max: 360)
                } detail: {
                    NavigationStack { GalleryView(showFilters: nil) }
                }
                .navigationSplitViewStyle(.balanced)
            } else {
                NavigationStack { GalleryView(showFilters: $showFilters) }
                    .sheet(isPresented: $showFilters) {
                        NavigationStack {
                            FilterList { showFilters = false }
                                .toolbar {
                                    ToolbarItem(placement: .confirmationAction) {
                                        Button("Done") { showFilters = false }
                                    }
                                }
                        }
                    }
            }
        }
        .task { await library.load() }
    }
}
