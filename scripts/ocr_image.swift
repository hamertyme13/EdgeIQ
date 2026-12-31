import AppKit
import Foundation
import ImageIO
import Vision

guard CommandLine.arguments.count == 2 else {
    FileHandle.standardError.write(Data("Image path is required.\n".utf8))
    exit(2)
}

let input = CommandLine.arguments[1]
let source = input == "-"
    ? CGImageSourceCreateWithData(FileHandle.standardInput.readDataToEndOfFile() as CFData, nil)
    : CGImageSourceCreateWithURL(URL(fileURLWithPath: input) as CFURL, nil)
guard
    let imageSource = source,
    let properties = CGImageSourceCopyPropertiesAtIndex(imageSource, 0, nil) as? [String: Any],
    let width = properties[kCGImagePropertyPixelWidth as String] as? Int,
    let height = properties[kCGImagePropertyPixelHeight as String] as? Int,
    width > 0, height > 0, width <= 8192, height <= 8192, width * height <= 25_000_000,
    let cgImage = CGImageSourceCreateImageAtIndex(imageSource, 0, nil)
else {
    FileHandle.standardError.write(Data("The image could not be decoded.\n".utf8))
    exit(3)
}

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
// A standalone multiplier such as "3x" is not a dictionary word.
request.usesLanguageCorrection = input != "-"
request.recognitionLanguages = ["en-US"]

do {
    try VNImageRequestHandler(cgImage: cgImage, options: [:]).perform([request])
    let observations = (request.results ?? []).sorted {
        if abs($0.boundingBox.midY - $1.boundingBox.midY) > 0.015 {
            return $0.boundingBox.midY > $1.boundingBox.midY
        }
        return $0.boundingBox.minX < $1.boundingBox.minX
    }
    let lines = observations.compactMap { $0.topCandidates(1).first?.string }
    print(lines.joined(separator: "\n"))
} catch {
    FileHandle.standardError.write(Data("Text recognition failed: \(error.localizedDescription)\n".utf8))
    exit(4)
}
