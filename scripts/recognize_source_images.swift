// Offline OCR of archived public source images. No network or account access.
import Foundation
import Vision
import ImageIO
import CoreGraphics

let arguments = CommandLine.arguments
guard arguments.count == 3 else { fatalError("usage: recognize_source_images manifest.json output-directory") }
let input = try Data(contentsOf: URL(fileURLWithPath: arguments[1]))
let records = try JSONSerialization.jsonObject(with: input) as! [[String: Any]]
let outputRoot = URL(fileURLWithPath: arguments[2], isDirectory: true)
try FileManager.default.createDirectory(at: outputRoot, withIntermediateDirectories: true)
for record in records {
    let id = record["sha256"] as! String
    let output = outputRoot.appendingPathComponent(id + ".json")
    if let previous = try? Data(contentsOf: output),
       let saved = try? JSONSerialization.jsonObject(with: previous) as? [String: Any],
       saved["pipeline_version"] as? String == "tiled-2" { continue }
    do {
        let url = URL(fileURLWithPath: record["path"] as! String)
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else { throw NSError(domain: "InvalidImage", code: 1) }
        let width = image.width, height = image.height
        var lines: [[String: Any]] = []
        // Long posters must be tiled: shrinking to one Vision input loses fine print.
        var top = 0
        while top < height {
            let tileHeight = min(2000, height - top)
            guard let tile = image.cropping(to: CGRect(x: 0, y: top, width: width, height: tileHeight)) else { break }
            let request = VNRecognizeTextRequest()
            request.recognitionLevel = .accurate
            request.recognitionLanguages = ["zh-Hant", "en-US"]
            request.usesLanguageCorrection = false
            request.revision = VNRecognizeTextRequestRevision3
            try VNImageRequestHandler(cgImage: tile).perform([request])
            for observation in request.results ?? [] {
                guard let candidate = observation.topCandidates(1).first else { continue }
                let box = observation.boundingBox
                let y = Double(top) + (1 - box.maxY) * Double(tileHeight)
                let x = box.minX * Double(width)
                if top > 0 && (1 - box.maxY) * Double(tileHeight) < 50 { continue }
                if top + tileHeight < height && box.minY * Double(tileHeight) < 50 { continue }
                let duplicate = lines.contains { line in
                    (line["text"] as! String) == candidate.string &&
                    abs((line["y"] as! Double) - y) < 20 && abs((line["x"] as! Double) - x) < 30
                }
                if !duplicate {
                    lines.append(["text": candidate.string, "confidence": candidate.confidence,
                        "x": x, "y": y, "width": box.width * Double(width),
                        "height": box.height * Double(tileHeight)])
                }
            }
            if top + tileHeight >= height { break }
            top += 1800
        }
        lines.sort { left, right in
            let ly = left["y"] as! Double, ry = right["y"] as! Double
            return abs(ly - ry) < 8 ? (left["x"] as! Double) < (right["x"] as! Double) : ly < ry
        }
        let document: [String: Any] = ["schema_version": 1, "pipeline_version": "tiled-2", "image_sha256": id,
            "recognizer": "Apple Vision accurate revision 3", "languages": ["zh-Hant", "en-US"],
            "os_version": ProcessInfo.processInfo.operatingSystemVersionString,
            "width": width, "height": height, "lines": lines,
            "text": lines.map { $0["text"] as! String }.joined(separator: "\n")]
        try JSONSerialization.data(withJSONObject: document, options: [.sortedKeys, .prettyPrinted]).write(to: output, options: .atomic)
        print(id + " " + String(lines.count)); fflush(stdout)
    } catch {
        fputs("OCR failed \(id): \(error)\n", stderr)
        exit(1)
    }
}
