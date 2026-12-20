import SwiftUI

/// The web sidebar: every way of narrowing the gallery, one at a time.
struct FilterList: View {
    @Environment(LibraryModel.self) private var library
    /// Called after a choice, to close the sheet on a narrow screen.
    var onPick: () -> Void = {}
    @State private var showMap = false
    @State private var showSettings = false

    var body: some View {
        @Bindable var library = library
        List {
            row("All Images", symbol: "square.grid.2x2", count: library.photos.count, filter: .all)
            if let results = library.chat.searchList {
                FilterRow(label: "Search Results", count: results.count, isSelected: isSearch, symbol: "magnifyingglass") {
                    library.showSearch(results)
                    onPick()
                }
            }

            section("By Date", "calendar") {
                TreeRows(nodes: library.dates, kind: "date", depth: 1, make: PhotoFilter.date, row: treeRow)
            }
            section("By Tag", "tag") {
                if library.tags.isEmpty { empty("No tags created yet.") }
                ForEach(library.tags) { row($0.name, count: $0.photoCount, depth: 1, filter: .tag($0.id)) }
            }
            section("By Album", "rectangle.stack") {
                if library.albums.isEmpty { empty("No albums created yet.") }
                ForEach(library.albums) { row($0.name, count: $0.photoCount, depth: 1, filter: .album($0.id)) }
            }
            section("By Trip", "suitcase") {
                Toggle("Show day outings", isOn: $library.showOutings)
                    .font(.subheadline)
                    .padding(.leading, FilterRow.indent)
                    .listRowBackground(Theme.surface)
                trips
            }
            section("By Individual", "person") { individuals }
            section("By Location", "mappin.and.ellipse") {
                FilterRow(label: mapLabel, depth: 1, isSelected: isMapSelection) { showMap = true }
                TreeRows(nodes: library.locations, kind: "location", depth: 1, make: PhotoFilter.location, row: treeRow)
                row("Location Unknown", count: library.unknownLocationCount, depth: 1, filter: .locationUnknown)
            }
            section("By Folder", "folder") {
                row("(Root)", count: library.rootFolderCount, depth: 1, filter: .folder(""))
                TreeRows(nodes: library.folders, kind: "folder", depth: 1, make: PhotoFilter.folder, row: treeRow)
            }
            section("By Type", "film") {
                ForEach(MediaType.allCases, id: \.self) { type in
                    row(
                        type.label,
                        count: type == .video ? library.videoCount : library.photos.count - library.videoCount,
                        depth: 1, filter: .type(type))
                }
            }

            Button {
                showSettings = true
            } label: {
                Label("Settings", systemImage: "gearshape").foregroundStyle(Theme.text)
            }
            .listRowBackground(Theme.surface)
        }
        .listStyle(.plain)
        .environment(\.defaultMinListRowHeight, 40)
        .scrollContentBackground(.hidden)
        .background(Theme.surface)
        .navigationTitle("Luminary")
        .navigationBarTitleDisplayMode(.inline)
        .sheet(isPresented: $showSettings) {
            NavigationStack { SettingsView() }
        }
        .fullScreenCover(isPresented: $showMap) {
            LocationMapPicker(initial: selectedOnMap) { ids in
                pick(.mapSelection(ids))
            }
            .environment(library)
        }
    }

    // MARK: Sections

    @ViewBuilder private var trips: some View {
        let years = tripsByYear(library.trips, showOutings: library.showOutings)
        if years.isEmpty {
            empty(library.trips.isEmpty ? "No trips found yet." : "No trips yet. Day outings are hidden.")
        }
        ForEach(years) { year in
            let key = "trips:\(year.year)"
            FilterRow(
                label: year.year, count: year.trips.count, depth: 1, isExpanded: library.expanded.contains(key),
                onToggle: { toggle(key) }, action: { toggle(key) })
            if library.expanded.contains(key) {
                ForEach(year.trips) { row($0.name, count: $0.photoCount, depth: 2, filter: .trip($0.id)) }
            }
        }
    }

    @ViewBuilder private var individuals: some View {
        let (sections, ungrouped) = individualSections(library.individuals, groups: library.groups)
        if library.individuals.isEmpty { empty("No individuals catalogued yet.") }
        ForEach(sections) { section in
            heading(section.group.name)
            ForEach(section.members) { individual($0, depth: 2) }
        }
        ForEach(ungrouped) { individual($0) }
        if !sections.isEmpty { heading("OTHER") }
        row("Unknown / Unmatched", symbol: "questionmark.circle", depth: 1, filter: .unmatched)
    }

    private func individual(_ individual: Individual, depth: Int = 1) -> some View {
        FilterRow(
            label: individual.name, depth: depth, isSelected: library.filter == .individual(individual.id),
            avatar: individual.hasRepresentativeThumbnail == true
                ? library.client.individualThumbnailURL(individual.id) : nil,
            symbol: individual.hasRepresentativeThumbnail == true ? nil : "person.crop.circle"
        ) { pick(.individual(individual.id)) }
    }

    private var isSearch: Bool {
        if case .search = library.filter { true } else { false }
    }

    private var selectedOnMap: Set<String> {
        if case .mapSelection(let ids) = library.filter { ids } else { [] }
    }
    private var isMapSelection: Bool { !selectedOnMap.isEmpty }
    private var mapLabel: String { isMapSelection ? "Map selection (\(selectedOnMap.count))" : "Choose on map…" }

    // MARK: Rows

    private func pick(_ filter: PhotoFilter) {
        library.select(filter)
        onPick()
    }

    private func toggle(_ key: String) {
        if library.expanded.remove(key) == nil { library.expanded.insert(key) }
    }

    @ViewBuilder private func section(_ title: String, _ symbol: String, @ViewBuilder content: () -> some View) -> some View {
        let key = "section:\(title)"
        let open = library.expanded.contains(key)
        Button {
            toggle(key)
        } label: {
            HStack {
                Label(title, systemImage: symbol).foregroundStyle(Theme.text)
                Spacer()
                Image(systemName: "chevron.right")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(Theme.muted)
                    .rotationEffect(.degrees(open ? 90 : 0))
            }
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .listRowBackground(Theme.surface)
        .accessibilityValue(open ? "expanded" : "collapsed")
        if open { content() }
    }

    private func row(
        _ label: String, symbol: String? = nil, count: Int? = nil, depth: Int = 0, filter: PhotoFilter
    ) -> FilterRow {
        FilterRow(label: label, count: count, depth: depth, isSelected: library.filter == filter, symbol: symbol) {
            pick(filter)
        }
    }

    private func treeRow(_ node: TreeNode, key: String, depth: Int, filter: PhotoFilter) -> FilterRow {
        FilterRow(
            label: node.label, count: node.count, depth: depth, isSelected: library.filter == filter,
            isExpanded: node.children.isEmpty ? nil : library.expanded.contains(key),
            onToggle: { toggle(key) }, action: { pick(filter) })
    }

    private func empty(_ text: String) -> some View {
        Text(text)
            .font(.footnote)
            .foregroundStyle(Theme.muted)
            .padding(.leading, FilterRow.indent)
            .listRowBackground(Theme.surface)
    }

    private func heading(_ text: String) -> some View {
        Text(text.uppercased())
            .font(.caption2.weight(.semibold))
            .foregroundStyle(Theme.muted)
            .padding(.leading, FilterRow.indent)
            .listRowBackground(Theme.surface)
    }
}

/// A tree's rows, flattened into the list: only opened branches appear.
private struct TreeRows: View {
    @Environment(LibraryModel.self) private var library
    var nodes: [TreeNode]
    var kind: String
    var depth: Int
    var make: (String) -> PhotoFilter
    var row: (TreeNode, String, Int, PhotoFilter) -> FilterRow

    var body: some View {
        ForEach(nodes) { node in
            let key = "\(kind):\(node.id)"
            row(node, key, depth, make(node.id))
            if library.expanded.contains(key) {
                TreeRows(nodes: node.children, kind: kind, depth: depth + 1, make: make, row: row)
            }
        }
    }
}

struct FilterRow: View {
    static let indent: CGFloat = 20

    var label: String
    var count: Int?
    var depth = 0
    var isSelected = false
    /// nil: nothing to open.
    var isExpanded: Bool?
    var avatar: URL?
    var symbol: String?
    var onToggle: () -> Void = {}
    var action: () -> Void

    var body: some View {
        HStack(spacing: 8) {
            // The chevron opens a branch; the label picks it. Two buttons, so
            // browsing the tree and filtering stay separate.
            if let isExpanded {
                Button(action: onToggle) {
                    Image(systemName: "chevron.right")
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(Theme.muted)
                        .rotationEffect(.degrees(isExpanded ? 90 : 0))
                        .frame(width: 28, height: 32)
                        .contentShape(.rect)
                }
                .buttonStyle(.borderless)
                .accessibilityLabel(isExpanded ? "Collapse \(label)" : "Expand \(label)")
            } else if depth > 0 {
                Color.clear.frame(width: 28, height: 1)
            }
            Button(action: action) {
                HStack(spacing: 8) {
                    if let avatar {
                        RemoteImage(url: avatar, symbol: "person.fill")
                            .frame(width: 26, height: 26)
                            .clipShape(.circle)
                    } else if let symbol {
                        Image(systemName: symbol).frame(width: 26).foregroundStyle(Theme.accentText)
                    }
                    Text(label)
                        .foregroundStyle(isSelected ? Theme.accentText : Theme.text)
                        .lineLimit(2)
                    Spacer(minLength: 8)
                    if let count, count > 0 {
                        Text(count.formatted()).font(.footnote).monospacedDigit().foregroundStyle(Theme.muted)
                    }
                }
                .contentShape(.rect)
            }
            .buttonStyle(.borderless)
            .accessibilityAddTraits(isSelected ? .isSelected : [])
        }
        .padding(.leading, CGFloat(max(0, depth - 1)) * Self.indent)
        .listRowBackground(isSelected ? Theme.selected : Theme.surface)
    }
}
