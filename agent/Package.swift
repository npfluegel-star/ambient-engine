// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "AmbientAgent",
    platforms: [.macOS(.v14)],  // SCScreenshotManager (screen OCR) needs 14+
    targets: [
        .executableTarget(
            name: "AmbientAgent",
            path: "Sources/AmbientAgent",
            swiftSettings: [
                // System-level glue; keep Swift 5 concurrency semantics to avoid
                // strict actor-isolation churn for AppKit/Carbon callbacks.
                .swiftLanguageMode(.v5)
            ]
        )
    ]
)
