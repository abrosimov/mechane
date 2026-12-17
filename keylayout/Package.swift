// swift-tools-version: 6.2
import PackageDescription

/// Every target compiles in Swift 6 mode with these on top: existential types
/// spelled `any`, imports visible only in the file that declares them, and
/// warnings that fail the build.
let strictTests: [SwiftSetting] = [
    .enableUpcomingFeature("ExistentialAny"),
    .enableUpcomingFeature("MemberImportVisibility"),
    .treatAllWarnings(as: .error),
]

/// Production code also marks unsafe code `unsafe` where it is used. Tests
/// leave it out: Swift Testing's `#require` expands to code it flags.
let strict: [SwiftSetting] = strictTests + [.strictMemorySafety()]

let package = Package(
    name: "keylayout",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "mechane-keylayout", targets: ["mechane-keylayout"])
    ],
    dependencies: [
        // Only for `swift package plugin swiftlint`; no target links it.
        .package(url: "https://github.com/SimplyDanny/SwiftLintPlugins", exact: "0.65.1")
    ],
    targets: [
        // Pure model, patching and XML output: no system calls, tested anywhere.
        .target(name: "KeyLayoutCore", swiftSettings: strict),
        // Reads installed layouts through Text Input Sources and UCKeyTranslate,
        // and registers, enables and disables input sources. Raw pointers stay
        // in CarbonBridge.swift.
        .target(name: "KeyLayoutSystem", dependencies: ["KeyLayoutCore"], swiftSettings: strict),
        .executableTarget(
            name: "mechane-keylayout",
            dependencies: ["KeyLayoutCore", "KeyLayoutSystem"],
            swiftSettings: strict
        ),
        .testTarget(name: "KeyLayoutCoreTests", dependencies: ["KeyLayoutCore"], swiftSettings: strictTests),
        .testTarget(
            name: "KeyLayoutSystemTests",
            dependencies: ["KeyLayoutCore", "KeyLayoutSystem"],
            swiftSettings: strictTests
        ),
    ]
)
