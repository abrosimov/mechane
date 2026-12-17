// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "keylayout",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "mechane-keylayout", targets: ["mechane-keylayout"]),
    ],
    targets: [
        // Pure model, patching and XML output: no system calls, tested anywhere.
        .target(name: "KeyLayoutCore"),
        // Reads installed layouts through Text Input Sources and UCKeyTranslate,
        // and registers, enables and disables input sources.
        .target(name: "KeyLayoutSystem", dependencies: ["KeyLayoutCore"]),
        .executableTarget(
            name: "mechane-keylayout",
            dependencies: ["KeyLayoutCore", "KeyLayoutSystem"]
        ),
        .testTarget(name: "KeyLayoutCoreTests", dependencies: ["KeyLayoutCore"]),
        .testTarget(name: "KeyLayoutSystemTests", dependencies: ["KeyLayoutCore", "KeyLayoutSystem"]),
    ]
)
