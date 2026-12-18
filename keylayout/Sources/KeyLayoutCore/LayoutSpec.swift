/// One generated layout: which system layout it copies and how the system
/// knows it.
public struct LayoutSpec: Equatable, Sendable {
    /// `keyboard` element IDs of the programmer layouts, one in the Roman and
    /// one in the Cyrillic range.
    private enum KeyboardID {
        static let enProg = -2_401
        static let ruProg = -19_601
    }

    public static let bundleIdentifier = "tech.abrosimov.keylayout.prog"
    public static let bundleName = "Prog"

    /// English and Russian with Option (+ Shift) + any symbol key typing the
    /// US symbol.
    public static let programmer: [Self] = [
        Self(
            name: "EN-Prog",
            keyboardID: KeyboardID.enProg,
            sourceID: "com.apple.keylayout.ABC",
            inputSourceID: "tech.abrosimov.keylayout.enprog",
            language: "en"
        ),
        Self(
            name: "RU-Prog",
            keyboardID: KeyboardID.ruProg,
            sourceID: "com.apple.keylayout.RussianWin",
            inputSourceID: "tech.abrosimov.keylayout.ruprog",
            language: "ru"
        ),
    ]

    /// Display name, also the `.keylayout` file name.
    public let name: String
    /// The `id` of the `keyboard` element. Negative for Unicode layouts; the
    /// range follows the script's range of system layout IDs (Roman 0-16383,
    /// Cyrillic 19456-21503), as layout editors assign them.
    public let keyboardID: Int
    /// The input source ID of the system layout whose keys it copies.
    public let sourceID: String
    /// The input source ID macOS gives the generated layout.
    public let inputSourceID: String
    /// ISO 639 code macOS reports as the layout's language.
    public let language: String

    public init(name: String, keyboardID: Int, sourceID: String, inputSourceID: String, language: String) {
        self.name = name
        self.keyboardID = keyboardID
        self.sourceID = sourceID
        self.inputSourceID = inputSourceID
        self.language = language
    }
}
