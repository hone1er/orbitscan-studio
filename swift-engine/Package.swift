// swift-tools-version: 5.10
// SPDX-License-Identifier: AGPL-3.0-or-later
import PackageDescription

let package = Package(
    name: "OrbitScanEngine",
    platforms: [
        .macOS(.v13)
    ],
    products: [
        .executable(name: "orbitscan-engine", targets: ["OrbitScanEngine"])
    ],
    targets: [
        .executableTarget(
            name: "OrbitScanEngine",
            path: "Sources/OrbitScanEngine",
            exclude: ["Shaders"]
        )
    ]
)
