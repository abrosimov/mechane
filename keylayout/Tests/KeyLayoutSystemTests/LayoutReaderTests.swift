import Testing

@testable import KeyLayoutCore
@testable import KeyLayoutSystem

/// Reads the system layouts every macOS installs, whether enabled or not.
@MainActor
struct LayoutReaderTests {
    @Test func readsABC() throws {
        let table = try LayoutReader.table(for: "com.apple.keylayout.ABC")
        #expect(table[.base, 0] == "a")
        #expect(table[.shift, 0] == "A")
        #expect(table[.base, 33] == "[")
        #expect(table[.shiftOption, 33] == "”")
        #expect(table[.command, 8] == "c")
        #expect(table[.base, 36] == "\r")
    }

    @Test func readsRussianPC() throws {
        let table = try LayoutReader.table(for: "com.apple.keylayout.RussianWin")
        #expect(table[.base, 0] == "ф")
        #expect(table[.base, 50] == "ё")
        #expect(table[.base, 44] == ".")
        #expect(table[.shift, 44] == ",")
        #expect(table[.command, 8] == "c")
    }

    @Test(arguments: LayoutSpec.programmer)
    func generatedTableTypesUSSymbolsWithOptionAndKeepsEverythingElse(spec: LayoutSpec) throws {
        let source = try LayoutReader.table(for: spec.sourceID)
        let generated = try Verifier.expected(for: spec)
        #expect(generated[.option, 33] == "[")
        #expect(generated[.shiftOption, 33] == "{")
        #expect(generated[.option, 43] == ",")
        #expect(generated[.shiftOption, 19] == "@")
        #expect(generated[.shiftOption, 41] == ":")
        for state in ModifierState.allCases where !state.hasOption {
            for key in LayoutReader.keyCodes {
                #expect(generated[state, key] == source[state, key])
            }
        }
    }

    @Test func unknownInputSourceIsAnError() {
        #expect(throws: KeyLayoutError.self) {
            try LayoutReader.table(for: "tech.abrosimov.keylayout.does-not-exist")
        }
    }
}
