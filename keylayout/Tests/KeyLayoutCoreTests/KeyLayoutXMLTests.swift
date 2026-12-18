import Foundation
import Testing

@testable import KeyLayoutCore

struct KeyLayoutXMLTests {
    static let spec = LayoutSpec(
        name: "Test", keyboardID: -2_401, sourceID: "com.apple.keylayout.ABC",
        inputSourceID: "tech.abrosimov.keylayout.test", language: "en"
    )

    @Test(arguments: [
        ("a", "a"),
        ("<", "&lt;"),
        ("&", "&amp;"),
        ("\"", "&quot;"),
        ("'", "&apos;"),
        ("\r", "&#x000D;"),
        ("\u{1B}", "&#x001B;"),
        ("\u{7F}", "&#x007F;"),
        ("\u{80}", "&#x0080;"),
        ("\u{85}", "&#x0085;"),
        ("\u{9F}", "&#x009F;"),
        ("\u{A0}", "\u{A0}"),
        ("\u{2028}", "&#x2028;"),
        ("ё", "ё"),
    ])
    func escapesMarkupAndControlCharacters(text: String, expected: String) {
        #expect(KeyLayoutXML.escape(text) == expected)
    }

    @Test func documentIsWellFormedAndHasOneKeyMapPerState() throws {
        var table = KeyTable()
        table[.base, 0] = "a"
        table[.shift, 0] = "A"
        table[.option, 33] = "["
        table[.base, 36] = "\r"
        let text = KeyLayoutXML.document(spec: Self.spec, table: table)
        // Foundation's parser reads XML 1.0 only, and the DTD is not needed to
        // check structure.
        let parsable =
            text
            .replacingOccurrences(of: #"<?xml version="1.1""#, with: #"<?xml version="1.0""#)
            .replacingOccurrences(of: "&#x000D;", with: "CR")
            .components(separatedBy: "\n").filter { !$0.hasPrefix("<!DOCTYPE") }.joined(separator: "\n")
        let document = try XMLDocument(xmlString: parsable)
        let selects = try document.nodes(forXPath: "/keyboard/modifierMap/keyMapSelect")
        let maps = try document.nodes(forXPath: "/keyboard/keyMapSet/keyMap")
        #expect(selects.count == ModifierState.allCases.count)
        #expect(maps.count == ModifierState.allCases.count)
        let option = try #require(ModifierState.allCases.firstIndex(of: .option))
        let optionKey = try document.nodes(forXPath: "/keyboard/keyMapSet/keyMap[@index='\(option)']/key[@code='33']")
        #expect((optionKey.first as? XMLElement)?.attribute(forName: "output")?.stringValue == "[")
        #expect(text.contains(#"<key code="36" output="&#x000D;"/>"#))
        #expect(text.contains(#"<keyboard group="126" id="-2401" name="Test" maxout="1">"#))
    }

    @Test func modifierPatternsAreDistinct() {
        let patterns = ModifierState.allCases.map(\.modifierKeys)
        #expect(Set(patterns).count == patterns.count)
    }

    @Test func bundlePlistNamesEachLayout() throws {
        let bundle = LayoutBundle(
            identifier: "tech.abrosimov.keylayout.test", name: "Test", version: "1.0",
            layouts: [(spec: Self.spec, table: KeyTable())]
        )
        let info = try PropertyListDecoder().decode(TestBundleInfo.self, from: bundle.infoPlist())
        #expect(info.test == LayoutInfo(inputSourceID: "tech.abrosimov.keylayout.test", intendedLanguage: "en"))
    }
}
