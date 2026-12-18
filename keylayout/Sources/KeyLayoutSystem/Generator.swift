import KeyLayoutCore

/// Builds the bundle `mechane-keylayout generate` writes.
@preconcurrency @MainActor
public enum Generator {
    /// Every programmer layout, read from its system source layout and patched.
    public static func programmerBundle(version: String) throws -> LayoutBundle {
        let layouts = try LayoutSpec.programmer.map { spec in
            (spec: spec, table: try Verifier.expected(for: spec))
        }
        return LayoutBundle(
            identifier: LayoutSpec.bundleIdentifier, name: LayoutSpec.bundleName, version: version, layouts: layouts
        )
    }
}
