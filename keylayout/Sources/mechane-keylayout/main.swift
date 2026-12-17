import Foundation
import KeyLayoutCore
import KeyLayoutSystem

let version = "0.1.0"

let usage = """
    usage: mechane-keylayout <command> [options]

    Programmer's keyboard layouts EN-Prog and RU-Prog: copies of ABC and
    Russian - PC where Option (+ Shift) + any symbol key types the US symbol.

    commands:
      generate --output <dir>      write Prog.bundle into <dir>, generated from
                                   the system layouts installed on this Mac
      enable --bundle <path> [--disable <input source id>]...
                                   register the bundle, enable EN-Prog and RU-Prog,
                                   then disable the listed input sources; prints
                                   "changed" when anything changed
      verify                       check that the installed EN-Prog and RU-Prog
                                   type what they should; exit 1 if not
      version                      print the version
    """

struct UsageError: Error, CustomStringConvertible {
    let description: String
}

/// `--name value` pairs; a name may repeat.
func options(_ arguments: ArraySlice<String>) throws -> [String: [String]] {
    var result: [String: [String]] = [:]
    var rest = arguments
    while let name = rest.popFirst() {
        guard name.hasPrefix("--"), let value = rest.popFirst() else {
            throw UsageError(description: "expected --option value, got \(name)")
        }
        result[String(name.dropFirst(2)), default: []].append(value)
    }
    return result
}

func single(_ options: [String: [String]], _ name: String) throws -> String {
    guard let values = options[name], values.count == 1, let value = values.first else {
        throw UsageError(description: "--\(name) is required once")
    }
    return value
}

@MainActor
func run(_ arguments: [String]) throws -> Int32 {
    guard let command = arguments.first else { throw UsageError(description: "no command") }
    let opts = try options(arguments.dropFirst())
    switch command {
    case "generate": return try generate(opts)
    case "enable": return try enable(opts)
    case "verify": return try verify()
    case "version":
        print(version)
        return 0
    default:
        throw UsageError(description: "unknown command \(command)")
    }
}

@MainActor
func generate(_ opts: [String: [String]]) throws -> Int32 {
    let output = URL(fileURLWithPath: try single(opts, "output"), isDirectory: true)
    let layouts = try LayoutSpec.programmer.map { spec in
        (spec: spec, table: try Verifier.expected(for: spec))
    }
    let bundle = LayoutBundle(
        identifier: LayoutSpec.bundleIdentifier, name: LayoutSpec.bundleName, version: version, layouts: layouts
    )
    print(try bundle.write(into: output).path)
    return 0
}

@MainActor
func enable(_ opts: [String: [String]]) throws -> Int32 {
    let bundle = URL(fileURLWithPath: try single(opts, "bundle"), isDirectory: true)
    try InputSources.register(bundle: bundle)
    var changed = false
    for spec in LayoutSpec.programmer {
        changed = try InputSources.enable(spec.inputSourceID) || changed
    }
    for id in opts["disable"] ?? [] {
        changed = try InputSources.disable(id) || changed
    }
    print(changed ? "changed" : "ok")
    return 0
}

@MainActor
func verify() throws -> Int32 {
    var passed = true
    for spec in LayoutSpec.programmer {
        let report = try Verifier.check(spec)
        let state = report.status.enabled ? "enabled" : "disabled"
        let ascii = report.status.asciiCapable ? "ASCII-capable" : "not ASCII-capable"
        let languages = report.status.languages.joined(separator: ",")
        print("\(spec.name) (\(spec.inputSourceID)): \(state), \(ascii), languages \(languages)")
        for difference in report.differences {
            print("  \(difference)")
        }
        if !report.status.enabled {
            print("  not enabled")
        }
        passed = passed && report.passed && report.status.enabled
        print(report.passed ? "  keys: ok" : "  keys: \(report.differences.count) differences")
    }
    return passed ? 0 : 1
}

do {
    exit(try run(Array(CommandLine.arguments.dropFirst())))
} catch let error as UsageError {
    FileHandle.standardError.write(Data("mechane-keylayout: \(error)\n\n\(usage)\n".utf8))
    exit(2)
} catch {
    FileHandle.standardError.write(Data("mechane-keylayout: \(error)\n".utf8))
    exit(1)
}
