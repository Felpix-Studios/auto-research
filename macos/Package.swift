// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "AutoResearch",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .executable(name: "AutoResearch", targets: ["AutoResearch"]),
    ],
    targets: [
        .executableTarget(
            name: "AutoResearch",
            path: "Sources/AutoResearch"
        ),
        .testTarget(
            name: "AutoResearchTests",
            dependencies: ["AutoResearch"],
            path: "Tests/AutoResearchTests"
        ),
    ]
)
