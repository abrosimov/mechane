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

    public static let usANSI: [ANSIKey: Pair] = [
        .grave: Pair(plain: "`", shifted: "~"),
        .digit1: Pair(plain: "1", shifted: "!"),
        .digit2: Pair(plain: "2", shifted: "@"),
        .digit3: Pair(plain: "3", shifted: "#"),
        .digit4: Pair(plain: "4", shifted: "$"),
        .digit5: Pair(plain: "5", shifted: "%"),
        .digit6: Pair(plain: "6", shifted: "^"),
        .digit7: Pair(plain: "7", shifted: "&"),
        .digit8: Pair(plain: "8", shifted: "*"),
        .digit9: Pair(plain: "9", shifted: "("),
        .digit0: Pair(plain: "0", shifted: ")"),
        .minus: Pair(plain: "-", shifted: "_"),
        .equal: Pair(plain: "=", shifted: "+"),
        .leftBracket: Pair(plain: "[", shifted: "{"),
        .rightBracket: Pair(plain: "]", shifted: "}"),
        .backslash: Pair(plain: "\\", shifted: "|"),
        .semicolon: Pair(plain: ";", shifted: ":"),
        .quote: Pair(plain: "'", shifted: "\""),
        .comma: Pair(plain: ",", shifted: "<"),
        .period: Pair(plain: ".", shifted: ">"),
        .slash: Pair(plain: "/", shifted: "?"),
    ]

    /// The table with the Option states of every symbol key replaced by the
    /// US output; every other state and key is left as it was.
    public static func apply(to table: KeyTable) -> KeyTable {
        var patched = table
        for state in ModifierState.allCases where state.hasOption {
            for (key, pair) in usANSI {
                patched[state, key.rawValue] = state.hasShift ? pair.shifted : pair.plain
            }
        }
        return patched
    }
}
