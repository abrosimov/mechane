/// Virtual key codes of the US ANSI keys that type a symbol or a digit, named
/// and numbered as Carbon's kVK_ANSI_* constants. KeyLayoutCore makes no system
/// calls, so it spells them out instead of importing Carbon.
public enum ANSIKey: UInt16, CaseIterable, Sendable {
    case backslash = 42
    case comma = 43
    case digit0 = 29
    case digit1 = 18
    case digit2 = 19
    case digit3 = 20
    case digit4 = 21
    case digit5 = 23
    case digit6 = 22
    case digit7 = 26
    case digit8 = 28
    case digit9 = 25
    case equal = 24
    case grave = 50
    case leftBracket = 33
    case minus = 27
    case period = 47
    case quote = 39
    case rightBracket = 30
    case semicolon = 41
    case slash = 44
}
