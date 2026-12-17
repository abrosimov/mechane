import Carbon
import Foundation

/// Finds, registers, enables and disables input sources of the current user.
/// None of this needs administrator rights.
@MainActor
public enum InputSources {
    public struct Status: Equatable, Sendable {
        public let id: String
        public let enabled: Bool
        public let asciiCapable: Bool
        public let languages: [String]
    }

    public static func find(_ id: String) throws -> TISInputSource {
        guard let source = lookup(id) else { throw KeyLayoutError.inputSourceNotFound(id) }
        return source
    }

    public static func lookup(_ id: String) -> TISInputSource? {
        let filter = [kTISPropertyInputSourceID as String: id] as CFDictionary
        guard let list = TISCreateInputSourceList(filter, true)?.takeRetainedValue() as? [TISInputSource] else {
            return nil
        }
        return list.first
    }

    public static func status(_ id: String) throws -> Status {
        let source = try find(id)
        return Status(
            id: id,
            enabled: bool(source, kTISPropertyInputSourceIsEnabled),
            asciiCapable: bool(source, kTISPropertyInputSourceIsASCIICapable),
            languages: strings(source, kTISPropertyInputSourceLanguages)
        )
    }

    /// Makes the layouts of a bundle known to the system without a logout.
    public static func register(bundle: URL) throws {
        let status = TISRegisterInputSource(bundle as CFURL)
        guard status == noErr else { throw KeyLayoutError.systemCall("TISRegisterInputSource(\(bundle.path))", status) }
    }

    /// Returns true when the source was disabled before.
    @discardableResult
    public static func enable(_ id: String) throws -> Bool {
        let source = try find(id)
        guard !bool(source, kTISPropertyInputSourceIsEnabled) else { return false }
        let status = TISEnableInputSource(source)
        guard status == noErr else { throw KeyLayoutError.systemCall("TISEnableInputSource(\(id))", status) }
        return true
    }

    /// Returns true when the source was enabled before. A source that is not
    /// installed counts as disabled.
    @discardableResult
    public static func disable(_ id: String) throws -> Bool {
        guard let source = lookup(id), bool(source, kTISPropertyInputSourceIsEnabled) else { return false }
        let status = TISDisableInputSource(source)
        guard status == noErr else { throw KeyLayoutError.systemCall("TISDisableInputSource(\(id))", status) }
        return true
    }

    static func bool(_ source: TISInputSource, _ key: CFString) -> Bool {
        guard let raw = TISGetInputSourceProperty(source, key) else { return false }
        return CFBooleanGetValue(Unmanaged<CFBoolean>.fromOpaque(raw).takeUnretainedValue())
    }

    static func strings(_ source: TISInputSource, _ key: CFString) -> [String] {
        guard let raw = TISGetInputSourceProperty(source, key) else { return [] }
        return Unmanaged<CFArray>.fromOpaque(raw).takeUnretainedValue() as? [String] ?? []
    }
}
