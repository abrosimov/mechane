import Foundation

/// A keyboard layout bundle as macOS loads it from `~/Library/Keyboard Layouts`:
/// `<Name>.bundle/Contents/Info.plist` plus one `.keylayout` per layout under
/// `Contents/Resources`. The `KLInfo_<name>` entries give each layout its input
/// source ID and language.
public struct LayoutBundle: Sendable {
    public let identifier: String
    public let name: String
    public let version: String
    public let layouts: [(spec: LayoutSpec, table: KeyTable)]

    public init(identifier: String, name: String, version: String, layouts: [(spec: LayoutSpec, table: KeyTable)]) {
        self.identifier = identifier
        self.name = name
        self.version = version
        self.layouts = layouts
    }

    public func infoPlist() throws -> Data {
        var info: [String: Any] = [
            "CFBundleIdentifier": identifier,
            "CFBundleName": name,
            "CFBundleShortVersionString": version,
            "CFBundleVersion": version,
        ]
        for (spec, _) in layouts {
            info["KLInfo_\(spec.name)"] = [
                "TICapsLockLanguageSwitchCapable": false,
                "TISInputSourceID": spec.inputSourceID,
                "TISIntendedLanguage": spec.language,
            ]
        }
        return try PropertyListSerialization.data(fromPropertyList: info, format: .xml, options: 0)
    }

    /// Writes `<directory>/<name>.bundle`, replacing an existing one.
    @discardableResult
    public func write(into directory: URL) throws -> URL {
        let fileManager = FileManager.default
        let bundleURL = directory.appendingPathComponent("\(name).bundle", isDirectory: true)
        let staging = directory.appendingPathComponent(".\(name).bundle.tmp", isDirectory: true)
        if fileManager.fileExists(atPath: staging.path) {
            try fileManager.removeItem(at: staging)
        }
        let resources = staging.appendingPathComponent("Contents/Resources", isDirectory: true)
        try fileManager.createDirectory(at: resources, withIntermediateDirectories: true)
        try infoPlist().write(to: staging.appendingPathComponent("Contents/Info.plist"))
        for (spec, table) in layouts {
            let document = KeyLayoutXML.document(spec: spec, table: table)
            try Data(document.utf8).write(to: resources.appendingPathComponent("\(spec.name).keylayout"))
        }
        if fileManager.fileExists(atPath: bundleURL.path) {
            _ = try fileManager.replaceItemAt(bundleURL, withItemAt: staging)
        } else {
            try fileManager.moveItem(at: staging, to: bundleURL)
        }
        return bundleURL
    }
}
