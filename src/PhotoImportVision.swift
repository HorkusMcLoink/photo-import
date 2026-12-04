// Photo Import: on-device image classification with Apple's Vision framework.
// Reads image file paths (one per line) on stdin; prints one JSON line per path on stdout:
//   {"p":"/path/img.jpg","l":[["mountain",0.93],["sky",0.88]]}
// Nothing leaves the Mac.
import Foundation
import Vision

setvbuf(stdout, nil, _IOLBF, 0)

while let line = readLine() {
    let path = line.trimmingCharacters(in: .whitespacesAndNewlines)
    if path.isEmpty { continue }
    var labels: [[Any]] = []
    autoreleasepool {
        let handler = VNImageRequestHandler(url: URL(fileURLWithPath: path), options: [:])
        let request = VNClassifyImageRequest()
        do {
            try handler.perform([request])
            if let results = request.results {
                let sorted = results.sorted { $0.confidence > $1.confidence }
                for obs in sorted where obs.confidence >= 0.25 {
                    labels.append([obs.identifier, Double(obs.confidence)])
                    if labels.count >= 30 { break }
                }
            }
        } catch {
            // unreadable image: report no labels
        }
    }
    let obj: [String: Any] = ["p": path, "l": labels]
    if let data = try? JSONSerialization.data(withJSONObject: obj),
       let s = String(data: data, encoding: .utf8) {
        print(s)
        fflush(stdout)
    }
}
