/// The Info.plist of the bundle `KeyLayoutXMLTests` writes, whose one layout is
/// named Test.
struct TestBundleInfo: Decodable {
    enum CodingKeys: String, CodingKey {
        case test = "KLInfo_Test"
    }

    let test: LayoutInfo
}
