/// The keys a programmer's layout takes over: every key of the US ANSI layout
/// that types a symbol or a digit, with what it types without and with Shift.
/// With Option they type the same in every generated layout, so a keyboard
/// that sends Option (+ Shift) + the US key gets the US symbol whatever
/// layout is selected.
public enum ProgrammerSymbols {
    public struct Pair: Equatable, Sendable {
        public let plain: String
        public let shifted: String
    }

    /// Virtual key codes of the ANSI layout (Carbon kVK_ANSI_*).
    public static let usANSI: [UInt16: Pair] = [
        50: Pair(plain: "`", shifted: "~"),
        18: Pair(plain: "1", shifted: "!"),
        19: Pair(plain: "2", shifted: "@"),
        20: Pair(plain: "3", shifted: "#"),
        21: Pair(plain: "4", shifted: "$"),
        23: Pair(plain: "5", shifted: "%"),
        22: Pair(plain: "6", shifted: "^"),
        26: Pair(plain: "7", shifted: "&"),
        28: Pair(plain: "8", shifted: "*"),
        25: Pair(plain: "9", shifted: "("),
        29: Pair(plain: "0", shifted: ")"),
        27: Pair(plain: "-", shifted: "_"),
        24: Pair(plain: "=", shifted: "+"),
        33: Pair(plain: "[", shifted: "{"),
        30: Pair(plain: "]", shifted: "}"),
        42: Pair(plain: "\\", shifted: "|"),
        41: Pair(plain: ";", shifted: ":"),
        39: Pair(plain: "'", shifted: "\""),
        43: Pair(plain: ",", shifted: "<"),
        47: Pair(plain: ".", shifted: ">"),
        44: Pair(plain: "/", shifted: "?"),
    ]

    /// The table with the Option states of every symbol key replaced by the
    /// US output; every other state and key is left as it was.
    public static func apply(to table: KeyTable) -> KeyTable {
        var patched = table
        for state in ModifierState.allCases where state.hasOption {
            for (key, pair) in usANSI {
                patched[state, key] = state.hasShift ? pair.shifted : pair.plain
            }
        }
        return patched
    }
}
