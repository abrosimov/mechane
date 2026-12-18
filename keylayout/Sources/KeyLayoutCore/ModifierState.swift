/// The modifier combinations a generated layout distinguishes. Every possible
/// combination falls into exactly one of them: Control wins over everything,
/// then Command, and without either the Shift, Caps Lock and Option states
/// are told apart.
public enum ModifierState: CaseIterable, Sendable, Hashable {
    case base
    case caps
    case capsOption
    case command
    case control
    case option
    case shift
    case shiftCaps
    case shiftCapsOption
    case shiftCommand
    case shiftOption

    /// Carbon's cmdKey, shiftKey, alphaLock, optionKey and controlKey shifted
    /// right by 8. KeyLayoutCore makes no system calls, so it spells them out
    /// instead of importing Carbon.
    private enum CarbonModifierBit {
        static let command: UInt32 = 1
        static let shift: UInt32 = 2
        static let alphaLock: UInt32 = 4
        static let option: UInt32 = 8
        static let control: UInt32 = 16
    }

    /// The state as UCKeyTranslate takes it: the Carbon modifier flags
    /// shifted right by 8.
    public var carbonKeyState: UInt32 {
        switch self {
        case .base: 0
        case .caps: CarbonModifierBit.alphaLock
        case .capsOption: CarbonModifierBit.alphaLock | CarbonModifierBit.option
        case .command: CarbonModifierBit.command
        case .control: CarbonModifierBit.control
        case .option: CarbonModifierBit.option
        case .shift: CarbonModifierBit.shift
        case .shiftCaps: CarbonModifierBit.shift | CarbonModifierBit.alphaLock
        case .shiftCapsOption: CarbonModifierBit.shift | CarbonModifierBit.alphaLock | CarbonModifierBit.option
        case .shiftCommand: CarbonModifierBit.shift | CarbonModifierBit.command
        case .shiftOption: CarbonModifierBit.shift | CarbonModifierBit.option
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
