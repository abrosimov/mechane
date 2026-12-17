import Carbon
import Foundation
import KeyLayoutCore

public enum KeyLayoutError: Error, CustomStringConvertible {
    case inputSourceNotFound(String)
    case noKeyLayoutData(String)
    case translateFailed(id: String, key: UInt16, status: OSStatus)
    case systemCall(String, OSStatus)

    public var description: String {
        switch self {
        case let .inputSourceNotFound(id): "no installed input source \(id)"
        case let .noKeyLayoutData(id): "input source \(id) has no Unicode key layout data"
        case let .translateFailed(id, key, status): "UCKeyTranslate failed for \(id), key \(key): OSStatus \(status)"
        case let .systemCall(call, status): "\(call) failed: OSStatus \(status)"
        }
    }
}

/// Reads what an installed layout types, through the same UCKeyTranslate call
/// text input uses.
@MainActor
public enum LayoutReader {
    /// The ANSI keyboard type. Karabiner-Elements presents every keyboard it
    /// handles as one ANSI virtual keyboard, so this is the type the layouts
    /// actually see.
    public static let ansiKeyboardType: UInt32 = 40
    /// Every virtual key code a Mac keyboard sends.
    public static let keyCodes: ClosedRange<UInt16> = 0 ... 127

    public static func table(for inputSourceID: String) throws -> KeyTable {
        let source = try InputSources.find(inputSourceID)
        guard let raw = TISGetInputSourceProperty(source, kTISPropertyUnicodeKeyLayoutData) else {
            throw KeyLayoutError.noKeyLayoutData(inputSourceID)
        }
        let data = Unmanaged<CFData>.fromOpaque(raw).takeUnretainedValue() as Data
        return try data.withUnsafeBytes { bytes in
            guard let base = bytes.baseAddress else { throw KeyLayoutError.noKeyLayoutData(inputSourceID) }
            let layout = base.assumingMemoryBound(to: UCKeyboardLayout.self)
            var table = KeyTable()
            for state in ModifierState.allCases {
                for key in keyCodes {
                    if let output = try translate(layout, key: key, state: state, id: inputSourceID) {
                        table[state, key] = output
                    }
                }
            }
            return table
        }
    }

    /// What one key types in one state from a fresh dead-key state. A dead key
    /// yields its own spacing character, so generated layouts have no dead keys.
    static func translate(
        _ layout: UnsafePointer<UCKeyboardLayout>, key: UInt16, state: ModifierState, id: String
    ) throws -> String? {
        var deadKeyState: UInt32 = 0
        var length = 0
        var chars = [UniChar](repeating: 0, count: 16)
        let status = UCKeyTranslate(
            layout,
            key,
            UInt16(kUCKeyActionDown),
            state.carbonKeyState,
            ansiKeyboardType,
            OptionBits(kUCKeyTranslateNoDeadKeysMask),
            &deadKeyState,
            chars.count,
            &length,
            &chars
        )
        guard status == noErr else { throw KeyLayoutError.translateFailed(id: id, key: key, status: status) }
        return length == 0 ? nil : String(utf16CodeUnits: chars, count: length)
    }
}
