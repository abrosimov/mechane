/// The modifier combinations a generated layout distinguishes. Every possible
/// combination falls into exactly one of them: Control wins over everything,
/// then Command, and without either the Shift, Caps Lock and Option states
/// are told apart.
public enum ModifierState: CaseIterable, Sendable, Hashable {
    case base
    case shift
    case caps
    case shiftCaps
    case option
    case shiftOption
    case capsOption
    case shiftCapsOption
    case command
    case shiftCommand
    case control

    /// The state as UCKeyTranslate takes it: the Carbon modifier flags
    /// shifted right by 8 (cmdKey 1, shiftKey 2, alphaLock 4, optionKey 8,
    /// controlKey 16).
    public var carbonKeyState: UInt32 {
        switch self {
        case .base: 0
        case .shift: 2
        case .caps: 4
        case .shiftCaps: 2 | 4
        case .option: 8
        case .shiftOption: 2 | 8
        case .capsOption: 4 | 8
        case .shiftCapsOption: 2 | 4 | 8
        case .command: 1
        case .shiftCommand: 1 | 2
        case .control: 16
        }
    }

    /// The `keys` attribute of the layout's `modifier` element. A modifier
    /// not listed must be up, one followed by `?` may be either.
    public var modifierKeys: String {
        switch self {
        case .base: ""
        case .shift: "anyShift"
        case .caps: "caps"
        case .shiftCaps: "anyShift caps"
        case .option: "anyOption"
        case .shiftOption: "anyShift anyOption"
        case .capsOption: "caps anyOption"
        case .shiftCapsOption: "anyShift caps anyOption"
        case .command: "command caps? anyOption?"
        case .shiftCommand: "anyShift command caps? anyOption?"
        case .control: "anyControl anyShift? caps? anyOption? command?"
        }
    }

    public var hasOption: Bool {
        switch self {
        case .option, .shiftOption, .capsOption, .shiftCapsOption: true
        default: false
        }
    }

    public var hasShift: Bool {
        switch self {
        case .shift, .shiftCaps, .shiftOption, .shiftCapsOption, .shiftCommand: true
        default: false
        }
    }
}
