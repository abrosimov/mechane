/// What every key of a layout types in every modifier state: virtual key code
/// to output. A key absent from a state types nothing in it.
public struct KeyTable: Equatable, Sendable {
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
            let hexadecimal = 16
            let shown = text.unicodeScalars.map { scalar in
                scalar.isASCIIControl
                    ? "U+" + String(scalar.value, radix: hexadecimal, uppercase: true) : String(scalar)
            }
            return "\"" + shown.joined() + "\""
        }
    }

    public private(set) var outputs: [ModifierState: [UInt16: String]]

    /// Keys with an output in any state, in ascending order.
    public var keyCodes: [UInt16] {
        Set(outputs.values.flatMap(\.keys)).sorted()
    }

    public init(outputs: [ModifierState: [UInt16: String]] = [:]) {
        self.outputs = outputs
    }

    /// Every (state, key) where the two tables differ, with both outputs.
    public func differences(from other: Self) -> [Difference] {
        var result: [Difference] = []
        let keys = Set(keyCodes).union(other.keyCodes).sorted()
        for state in ModifierState.allCases {
            for key in keys where self[state, key] != other[state, key] {
                result.append(Difference(state: state, key: key, actual: self[state, key], expected: other[state, key]))
            }
        }
        return result
    }

    public subscript(state: ModifierState, key: UInt16) -> String? {
        get { outputs[state]?[key] }
        set { outputs[state, default: [:]][key] = newValue }
    }
}
