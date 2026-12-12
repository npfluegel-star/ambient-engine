import Foundation

/// Talks to the brain's localhost surfacing API (127.0.0.1:8765).
struct CatchSummary: Codable {
    let catch_id: String
    let trigger: String
    let headline: String?
    let rationale: String?
    let suggested_prompt: String?
    let summary: String?
    let created_at: String?
    let relevance: Double?
}

final class BrainClient {
    private let base = URL(string: "http://127.0.0.1:8765")!
    private let session = URLSession(configuration: .ephemeral)

    func newCatches(_ done: @escaping ([CatchSummary]) -> Void) {
        let url = base.appendingPathComponent("catches")
        session.dataTask(with: url) { data, _, _ in
            guard let data,
                  let wrap = try? JSONDecoder().decode([String: [CatchSummary]].self, from: data),
                  let list = wrap["catches"]
            else { return done([]) }
            done(list)
        }.resume()
    }

    func act(catchID: String, action: String, _ done: @escaping (Bool) -> Void = { _ in }) {
        var req = URLRequest(url: base.appendingPathComponent("act"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(
            withJSONObject: ["catch_id": catchID, "action": action])
        session.dataTask(with: req) { _, resp, _ in
            done((resp as? HTTPURLResponse)?.statusCode == 200)
        }.resume()
    }

    /// 👍/👎 a catch, with an optional "why" note on a 👎.
    func grade(catchID: String, verdict: String, note: String? = nil,
               _ done: @escaping (Bool) -> Void = { _ in }) {
        var body: [String: Any] = ["catch_id": catchID, "verdict": verdict]
        if let note, !note.isEmpty { body["note"] = note }
        var req = URLRequest(url: base.appendingPathComponent("grade"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        session.dataTask(with: req) { _, resp, _ in
            done((resp as? HTTPURLResponse)?.statusCode == 200)
        }.resume()
    }

    func health(_ done: @escaping (Bool) -> Void) {
        session.dataTask(with: base.appendingPathComponent("health")) { _, resp, _ in
            done((resp as? HTTPURLResponse)?.statusCode == 200)
        }.resume()
    }

    func wipe(_ done: @escaping (Bool) -> Void = { _ in }) {
        var req = URLRequest(url: base.appendingPathComponent("wipe"))
        req.httpMethod = "POST"
        session.dataTask(with: req) { _, resp, _ in
            done((resp as? HTTPURLResponse)?.statusCode == 200)
        }.resume()
    }

    func status(_ done: @escaping ([String: Any]?) -> Void) {
        session.dataTask(with: base.appendingPathComponent("status")) { data, _, _ in
            guard let data,
                  let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
            else { return done(nil) }
            done(obj)
        }.resume()
    }
}
