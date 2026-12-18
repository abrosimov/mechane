extension Unicode.Scalar {
    /// U+0000 to U+001F and U+007F: the ASCII characters that print nothing.
    var isASCIIControl: Bool {
        isASCII && properties.generalCategory == .control
    }
}
