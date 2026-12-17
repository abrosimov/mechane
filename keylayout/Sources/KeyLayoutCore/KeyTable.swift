/// What every key of a layout types in every modifier state: virtual key code
/// to output. A key absent from a state types nothing in it.
public struct KeyTable: Equatable, Sendable {
    public private(set) var outputs: [ModifierState: [UInt16: String]]

    public init(outputs: [ModifierState: [UInt16: String]] = [:]) {
        self.outputs = outputs
    }

    public subscript(state: ModifierState, key: UInt16) -> String? {
        get { outputs[state]?[key] }
        set { outputs[state, default: [:]][key] = newValue }
    }

    /// Keys with an output in any state, in ascending order.
    public var keyCodes: [UInt16] {
        Set(outputs.values.flatMap(\.keys)).sorted()
    }

    /// Every (state, key) where the two tables differ, with both outputs.
    public func differences(from other: KeyTable) -> [Difference] {
        var result: [Difference] = []
        let keys = Set(keyCodes).union(other.keyCodes).sorted()
        for state in ModifierState.allCases {
            for key in keys where self[state, key] != other[state, key] {
                result.append(Difference(state: state, key: key, actual: self[state, key], expected: other[state, key]))
            }
        }
        return result
    }

    public struct Difference: Equatable, Sendable, CustomStringConvertible {
        public let state: ModifierState
        public let key: UInt16
        public let actual: String?
        public let expected: String?

        public var description: String {
            "key \(key) in \(state): got \(Self.show(actual)), want \(Self.show(expected))"
        }

        static func show(_ text: String?) -> String {
            guard let text else { return "nothing" }
            let shown = text.unicodeScalars.map { scalar in
                scalar.value < 0x20 || scalar.value == 0x7F
                    ? "U+" + String(scalar.value, radix: 16, uppercase: true)
                    : String(scalar)
            }
            return "\"" + shown.joined() + "\""
        }
    }
}
