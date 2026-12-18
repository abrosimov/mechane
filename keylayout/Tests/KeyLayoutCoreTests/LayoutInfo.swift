/// One `KLInfo_<name>` entry of a layout bundle's Info.plist.
struct LayoutInfo: Decodable, Equatable {
    enum CodingKeys: String, CodingKey {
        case inputSourceID = "TISInputSourceID"
        case intendedLanguage = "TISIntendedLanguage"
    }

    let inputSourceID: String
    let intendedLanguage: String
}
