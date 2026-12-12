import Foundation

/// Reads the shared `config.json` (denylist + paused) written by the brain/CLI
/// and the menubar. Hot-reloads every 5s; mutations write atomically.
final class Settings {
    private let url: URL
    private let queue = DispatchQueue(label: "com.ambient.agent.settings")
    private var timer: Timer?
    private var _paused = false
    private var _denylist: Set<String> = []
    private var _redaction = true
    private var _redactPII = true
    private var _mode = "denylist"
    private var _allowlist: Set<String> = []
    private var _sensitiveKeywords: [String] = []
    private var _captureCalendar = true

    init() {
        url = SpoolWriter.resolveDataDir().appendingPathComponent("config.json")
        reload()
    }

    func start() {
        let t = Timer(timeInterval: 5, repeats: true) { [weak self] _ in self?.reload() }
        RunLoop.main.add(t, forMode: .common)
        timer = t
    }

    var isPaused: Bool { queue.sync { _paused } }
    var redactionOn: Bool { queue.sync { _redaction } }
    var redactPII: Bool { queue.sync { _redactPII } }
    /// Read the Mac's calendar (EventKit) into the store. Off → no calendar capture.
    var captureCalendar: Bool { queue.sync { !_paused && _captureCalendar } }

    func isDenied(_ bundle: String?) -> Bool {
        guard let bundle else { return false }
        return queue.sync { _denylist.contains(bundle) }
    }

    /// App-level allowance, mode-aware (denylist vs allowlist), excluding pause.
    func appAllowed(_ bundle: String?) -> Bool {
        queue.sync {
            if _mode == "allowlist" {
                guard let b = bundle else { return false }
                return _allowlist.contains(b)
            }
            guard let b = bundle else { return true }
            return !_denylist.contains(b)
        }
    }

    /// Whether a window title matches a sensitive keyword (suppresses content).
    func titleSensitive(_ title: String?) -> Bool {
        guard let t = title?.lowercased(), !t.isEmpty else { return false }
        return queue.sync { _sensitiveKeywords.contains { !$0.isEmpty && t.contains($0) } }
    }

    /// Whether to capture CONTENT (title/keystrokes/screen) for this context.
    func contentAllowed(bundle: String?, title: String?) -> Bool {
        !isPaused && appAllowed(bundle) && !titleSensitive(title)
    }

    private func reload() {
        guard let obj = readFile() else { return }
        queue.sync { apply(obj) }
    }

    private func apply(_ obj: [String: Any]) {
        _paused = obj["paused"] as? Bool ?? false
        _redaction = obj["redaction"] as? Bool ?? true
        _redactPII = obj["redact_pii"] as? Bool ?? true
        _mode = obj["capture_mode"] as? String ?? "denylist"
        _captureCalendar = obj["capture_calendar"] as? Bool ?? true
        if let list = obj["denylist_bundles"] as? [String] { _denylist = Set(list) }
        if let list = obj["allowlist_bundles"] as? [String] { _allowlist = Set(list) }
        if let kws = obj["sensitive_title_keywords"] as? [String] {
            _sensitiveKeywords = kws.map { $0.lowercased() }
        }
    }

    /// Redact free text per the current settings (no-op when redaction is off).
    func redacted(_ text: String?) -> String? {
        redactionOn ? Redactor.redact(text, pii: redactPII) : text
    }

    private func readFile() -> [String: Any]? {
        guard let data = try? Data(contentsOf: url) else { return nil }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    // MARK: mutations (menubar)

    func setPaused(_ value: Bool) { mutate { $0["paused"] = value } }

    func addToDenylist(_ bundle: String) {
        mutate { obj in
            var list = (obj["denylist_bundles"] as? [String]) ?? []
            if !list.contains(bundle) { list.append(bundle) }
            obj["denylist_bundles"] = list
        }
    }

    private func mutate(_ change: (inout [String: Any]) -> Void) {
        queue.sync {
            var obj = readFile() ?? [:]
            change(&obj)
            if let data = try? JSONSerialization.data(
                withJSONObject: obj, options: [.prettyPrinted, .sortedKeys]) {
                // Atomic write — the old tmp+replaceItemAt swallowed errors, so pause
                // could silently fail to persist and revert on the next 5s reload.
                try? data.write(to: url, options: .atomic)
            }
            apply(obj)
        }
    }
}
