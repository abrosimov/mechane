/// What the process exits with: 1 when a check fails or a system call does,
/// 2 when the command line is wrong.
enum ExitStatus {
    static let success: Int32 = 0
    static let failure: Int32 = 1
    static let usage: Int32 = 2
}
