import Carbon

public enum KeyLayoutError: Error, CustomStringConvertible {
    case inputSourceNotFound(String)
    case noKeyLayoutData(String)
    case systemCall(String, OSStatus)
    case translateFailed(id: String, key: UInt16, status: OSStatus)

    public var description: String {
        switch self {
        case .inputSourceNotFound(let id): "no installed input source \(id)"
        case .noKeyLayoutData(let id): "input source \(id) has no Unicode key layout data"
        case .translateFailed(let id, let key, let status):
            "UCKeyTranslate failed for \(id), key \(key): OSStatus \(status)"
        case .systemCall(let call, let status): "\(call) failed: OSStatus \(status)"
        }
    }
}
