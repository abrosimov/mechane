import KeyLayoutCore

/// Compares what an installed generated layout types with what it should:
/// its system source layout with the programmer symbols applied.
@preconcurrency @MainActor
public enum Verifier {
    public struct Report: Sendable {
        public let spec: LayoutSpec
        public let status: InputSources.Status
        public let differences: [KeyTable.Difference]

        public var passed: Bool { differences.isEmpty }
    }

    public static func expected(for spec: LayoutSpec) throws -> KeyTable {
        ProgrammerSymbols.apply(to: try LayoutReader.table(for: spec.sourceID))
    }

    public static func check(_ spec: LayoutSpec) throws -> Report {
        let status = try InputSources.status(spec.inputSourceID)
        let actual = try LayoutReader.table(for: spec.inputSourceID)
        return Report(spec: spec, status: status, differences: actual.differences(from: try expected(for: spec)))
    }
}
