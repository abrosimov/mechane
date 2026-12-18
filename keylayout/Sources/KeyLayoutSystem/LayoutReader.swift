import Carbon
import Foundation
import KeyLayoutCore

/// Reads what an installed layout types, through the same UCKeyTranslate call
/// text input uses.
@preconcurrency @MainActor
public enum LayoutReader {
    /// The ANSI keyboard type. Karabiner-Elements presents every keyboard it
    /// handles as one ANSI virtual keyboard, so this is the type the layouts
    /// actually see.
    public static let ansiKeyboardType: UInt32 = 40
    /// Every virtual key code a Mac keyboard sends.
    public static let keyCodes: ClosedRange<UInt16> = 0...127

    public static func table(for inputSourceID: String) throws -> KeyTable {
        let source = try InputSources.find(inputSourceID)
        guard let layout = CarbonBridge.data(source, kTISPropertyUnicodeKeyLayoutData), !layout.isEmpty else {
            throw KeyLayoutError.noKeyLayoutData(inputSourceID)
        }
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

    /// What one key types in one state from a fresh dead-key state. A dead key
    /// yields its own spacing character, so generated layouts have no dead keys.
    static func translate(_ layout: Data, key: UInt16, state: ModifierState, id: String) throws -> String? {
        do {
            return try CarbonBridge.translate(
                layout: layout, key: key, modifierState: state.carbonKeyState, keyboardType: ansiKeyboardType
            )
        } catch {
            throw KeyLayoutError.translateFailed(id: id, key: key, status: error.status)
        }
    }
}
