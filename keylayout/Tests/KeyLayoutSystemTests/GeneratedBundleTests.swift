import Foundation
import Testing

@testable import KeyLayoutCore
@testable import KeyLayoutSystem

/// Writes the bundle `generate` writes, from the layouts installed on this Mac,
/// and checks it against the files macOS reads it with.
@MainActor
struct GeneratedBundleTests {
    static let dtd = "file://localhost/System/Library/DTDs/KeyboardLayout.dtd"

    @Test func bundleHasAnInfoPlistAndDTDValidLayouts() throws {
        let fileManager = FileManager.default
        let directory = fileManager.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try fileManager.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? fileManager.removeItem(at: directory) }

        let bundleURL = try Generator.programmerBundle(version: "0.0.0").write(into: directory)

        let infoData = try Data(contentsOf: bundleURL.appendingPathComponent("Contents/Info.plist"))
        let info = try #require(
            try PropertyListSerialization.propertyList(from: infoData, format: nil) as? [String: Any]
        )
        #expect(info["CFBundleIdentifier"] as? String == LayoutSpec.bundleIdentifier)
        for spec in LayoutSpec.programmer {
            let url = bundleURL.appendingPathComponent("Contents/Resources/\(spec.name).keylayout")
            let text = try String(contentsOf: url, encoding: .utf8)
            #expect(text.contains(#"<!DOCTYPE keyboard SYSTEM "\#(Self.dtd)">"#))
            let document = try XMLDocument(xmlString: Self.asXML10(text), options: [.documentValidate])
            #expect(document.rootElement()?.attribute(forName: "name")?.stringValue == spec.name)
        }
    }

    @Test func validationRejectsADocumentTheDTDForbids() {
        let invalid = """
            <?xml version="1.0" encoding="UTF-8"?>
            <!DOCTYPE keyboard SYSTEM "\(Self.dtd)">
            <keyboard group="126" id="-1" name="Invalid"><unknown/></keyboard>
            """
        #expect(throws: (any Error).self) {
            try XMLDocument(xmlString: invalid, options: [.documentValidate])
        }
    }

    /// Foundation's parser reads XML 1.0, which forbids references to control
    /// characters other than tab, line feed and carriage return. Each becomes
    /// a placeholder; `output` is plain character data to the DTD.
    static func asXML10(_ text: String) -> String {
        text
            .replacingOccurrences(of: #"<?xml version="1.1""#, with: #"<?xml version="1.0""#)
            .replacingOccurrences(of: "&#x00(0[0-8BCEF]|1[0-9A-F]);", with: "?", options: .regularExpression)
    }
}
