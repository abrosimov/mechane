import Carbon

/// An OSStatus other than `noErr` from a Carbon call.
struct CarbonStatus: Error {
    let status: OSStatus
}
