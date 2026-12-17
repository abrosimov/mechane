import Testing

@testable import KeyLayoutCore

struct ProgrammerSymbolsTests {
    /// A source table where every key types a marker for its state, so a test
    /// can tell which outputs the patch replaced.
    static func markerTable() -> KeyTable {
        var table = KeyTable()
        for state in ModifierState.allCases {
            for key: UInt16 in [0, 33, 43, 50, 123] {
                table[state, key] = "\(state)-\(key)"
            }
        }
        return table
    }

    @Test(arguments: [
        (UInt16(33), ModifierState.option, "["),
        (33, .shiftOption, "{"),
        (33, .capsOption, "["),
        (33, .shiftCapsOption, "{"),
        (43, .option, ","),
        (43, .shiftOption, "<"),
        (50, .option, "`"),
        (50, .shiftOption, "~"),
    ])
    func optionStatesOfSymbolKeysTypeTheUSSymbol(key: UInt16, state: ModifierState, expected: String) {
        let patched = ProgrammerSymbols.apply(to: Self.markerTable())
        #expect(patched[state, key] == expected)
    }

    @Test(arguments: ModifierState.allCases.filter { !$0.hasOption })
    func statesWithoutOptionAreUnchanged(state: ModifierState) {
        let source = Self.markerTable()
        let patched = ProgrammerSymbols.apply(to: source)
        for key: UInt16 in [0, 33, 43, 50, 123] {
            #expect(patched[state, key] == source[state, key])
        }
    }

    @Test func keysOutsideTheSymbolSetAreUnchangedWithOption() {
        let source = Self.markerTable()
        let patched = ProgrammerSymbols.apply(to: source)
        for state in ModifierState.allCases where state.hasOption {
            #expect(patched[state, 0] == source[state, 0])
            #expect(patched[state, 123] == source[state, 123])
        }
    }

    @Test func coversEveryCharacterTheKeyboardSends() {
        let sent = Set("~@!#$%^&*()_+-={}[]|\\:;\"'<>,.?/`".map(String.init))
        let typed = Set(ProgrammerSymbols.usANSI.values.flatMap { [$0.plain, $0.shifted] })
        #expect(sent.isSubset(of: typed))
    }
}
