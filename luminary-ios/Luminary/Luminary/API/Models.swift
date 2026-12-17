import Foundation

// The JSON the API returns (docs/openapi.json), decoded with
// .convertFromSnakeCase. Only the fields the app reads are listed.

nonisolated struct SessionInfo: Decodable, Sendable, Equatable {
    var authEnabled: Bool
    var guestMode: Bool
    var authenticated: Bool
    var role: String?
    var displayName: String?
    var methods: [String]
    var signedIn: Bool
}

nonisolated struct Photo: Decodable, Sendable, Identifiable, Hashable {
    var id: String
    var filename: String
    var contentType: String?
    var width: Int?
    var height: Int?
    var createdAt: String?
    var latitude: Double?
    var longitude: Double?
    var locationName: String?
    var locationCountry: String?
    var locationState: String?
    var locationCity: String?
    var description: String?
    var checksum: String?
    var mediaKind: String?
    var durationSeconds: Double?
    var rotation: Int?

    var isVideo: Bool { mediaKind == "video" }
    var isAnimated: Bool { mediaKind == "animated" }
}

nonisolated struct Tag: Decodable, Sendable, Identifiable, Hashable {
    var id: String
    var name: String
    var photoCount: Int?
}

nonisolated struct Individual: Decodable, Sendable, Identifiable, Hashable {
    var id: String
    var name: String
    var kind: String?
    var hasRepresentativeThumbnail: Bool?
    var groupId: String?
    var sortOrder: Int?
}

nonisolated struct IndividualGroup: Decodable, Sendable, Identifiable, Hashable {
    var id: String
    var name: String
    var sortOrder: Int?
}

nonisolated struct Album: Decodable, Sendable, Identifiable, Hashable {
    var id: String
    var name: String
    var isDefault: Bool?
    var photoCount: Int?
}

nonisolated struct Trip: Decodable, Sendable, Identifiable, Hashable {
    var id: String
    var name: String
    var kind: String
    var startAt: String?
    var endAt: String?
    var photoCount: Int?
}

nonisolated struct TripStop: Decodable, Sendable, Hashable {
    var latitude: Double
    var longitude: Double
    var count: Int
    var firstAt: String
    var lastAt: String
    var place: String?
    var photoIds: [String]
}

nonisolated struct TripHome: Decodable, Sendable, Hashable {
    var latitude: Double
    var longitude: Double
    var name: String
}

nonisolated struct TripLocations: Decodable, Sendable, Hashable {
    var stops: [TripStop]
    var route: [Int]
    var home: TripHome?
    var unlocatedCount: Int
}

nonisolated struct FaceBox: Decodable, Sendable, Identifiable, Hashable {
    var id: String
    var x1: Double
    var y1: Double
    var x2: Double
    var y2: Double
    var personId: String?
    var tagSource: String?
    var kind: String?
}

nonisolated struct PhotoTag: Decodable, Sendable, Identifiable, Hashable {
    var id: String
    var name: String
}

nonisolated struct About: Decodable, Sendable {
    var version: String?
    var year: Int
}

nonisolated struct PhotoList: Decodable, Sendable { var photos: [Photo] }
nonisolated struct PhotoIdList: Decodable, Sendable { var photoIds: [String] }
nonisolated struct TagList: Decodable, Sendable { var tags: [Tag] }
nonisolated struct PhotoTagList: Decodable, Sendable { var tags: [PhotoTag] }
nonisolated struct IndividualList: Decodable, Sendable { var individuals: [Individual] }
nonisolated struct GroupList: Decodable, Sendable { var groups: [IndividualGroup] }
nonisolated struct AlbumList: Decodable, Sendable { var albums: [Album] }
nonisolated struct TripList: Decodable, Sendable { var trips: [Trip] }
nonisolated struct FaceList: Decodable, Sendable { var faces: [FaceBox] }
