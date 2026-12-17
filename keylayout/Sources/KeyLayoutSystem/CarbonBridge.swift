import Carbon
import Foundation

/// An OSStatus other than `noErr` from a Carbon call.
struct CarbonStatus: Error {
    let status: OSStatus
}

/// The only code in the package that handles raw pointers. Text Input Sources
/// and UCKeyTranslate are C APIs with no pointer-free alternative: properties
/// come back as untyped pointers and the key layout is read through one. Every
/// function here returns Swift values, so the rest of the package needs no
/// `unsafe`.
@MainActor
enum CarbonBridge {
    /// Installed input sources with this ID, enabled or not.
    static func inputSources(withID id: String) -> [TISInputSource] {
        let filter = [kTISPropertyInputSourceID as String: id] as CFDictionary
        // TISCreateInputSourceList follows the Create rule: the caller owns the list.
        guard let list = unsafe TISCreateInputSourceList(filter, true)?.takeRetainedValue() else {
            return []
        }
        return list as? [TISInputSource] ?? []
    }

    // TISGetInputSourceProperty follows the Get rule: the source owns the
    // value, so it is taken unretained.

    static func bool(_ source: TISInputSource, _ key: CFString) -> Bool {
        guard let raw = unsafe TISGetInputSourceProperty(source, key) else { return false }
        return unsafe CFBooleanGetValue(Unmanaged<CFBoolean>.fromOpaque(raw).takeUnretainedValue())
    }

    static func strings(_ source: TISInputSource, _ key: CFString) -> [String] {
        guard let raw = unsafe TISGetInputSourceProperty(source, key) else { return [] }
        return unsafe Unmanaged<CFArray>.fromOpaque(raw).takeUnretainedValue() as? [String] ?? []
    }

    static func data(_ source: TISInputSource, _ key: CFString) -> Data? {
        guard let raw = unsafe TISGetInputSourceProperty(source, key) else { return nil }
        return unsafe Unmanaged<CFData>.fromOpaque(raw).takeUnretainedValue() as Data
    }

    /// What one key types with the given Carbon modifier state from a fresh
    /// dead-key state, reading `layout` as a `uchr` key layout. A dead key
    /// yields its own spacing character.
    static func translate(
        layout: Data, key: UInt16, modifierState: UInt32, keyboardType: UInt32
    ) throws(CarbonStatus) -> String? {
        var deadKeyState: UInt32 = 0
        var length = 0
        var chars = [UniChar](repeating: 0, count: 16)
        let capacity = chars.count
        let status: OSStatus = unsafe layout.withUnsafeBytes { bytes in
            guard let base = bytes.baseAddress else { return OSStatus(paramErr) }
            return unsafe UCKeyTranslate(
                base.assumingMemoryBound(to: UCKeyboardLayout.self),
                key,
                UInt16(kUCKeyActionDown),
                modifierState,
                keyboardType,
                OptionBits(kUCKeyTranslateNoDeadKeysMask),
                &deadKeyState,
                capacity,
                &length,
                &chars
            )
        }
        guard status == noErr else { throw CarbonStatus(status: status) }
        return length == 0 ? nil : String(decoding: chars.prefix(length), as: UTF16.self)
    }
}
