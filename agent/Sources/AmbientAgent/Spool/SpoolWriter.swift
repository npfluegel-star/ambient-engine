import Foundation

/// Append-only NDJSON spool writer with daily rotation.
///
/// One JSON object per line, flushed and fsync'd on write so the Python tailer
/// sees events promptly and nothing is lost across a crash. Files live in
/// `<dataDir>/spool/events-YYYYMMDD.ndjson` with owner-only perms.
final class SpoolWriter {
    private let spoolDir: URL
    private let queue = DispatchQueue(label: "com.ambient.agent.spool")
    private let encoder: JSONEncoder
    private let crypto = SpoolCrypto()
    private var handle: FileHandle?
    private var currentStamp: String = ""

    init() {
        self.spoolDir = SpoolWriter.resolveDataDir().appendingPathComponent("spool")
        self.encoder = JSONEncoder()
        // Compact single-line output; key order doesn't matter to the brain.
        self.encoder.outputFormatting = []
        try? FileManager.default.createDirectory(
            at: spoolDir, withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700])
    }

    /// Resolve `<dataDir>`: AMBIENT_DATA_DIR override, else App Support/Ambient.
    static func resolveDataDir() -> URL {
        if let override = ProcessInfo.processInfo.environment["AMBIENT_DATA_DIR"],
           !override.isEmpty {
            return URL(fileURLWithPath: (override as NSString).expandingTildeInPath)
        }
        let base = FileManager.default.urls(
            for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return base.appendingPathComponent("Ambient")
    }

    /// Append any Encodable record (Event, CalendarRecord, …) as one spool line.
    func write<T: Encodable>(_ record: T) {
        queue.async { [weak self] in
            guard let self else { return }
            guard let json = try? self.encoder.encode(record) else { return }
            self.rotateIfNeeded()
            guard let handle = self.handle else { return }
            // Encrypt the line when the shared key is present; else plaintext
            // (the brain reads both). Raw capture is already redacted upstream.
            self.crypto.reloadIfNeeded()
            let line = self.crypto.encrypt(json) ?? json
            handle.write(line)
            handle.write(Data([0x0A]))  // newline
            try? handle.synchronize()
        }
    }

    private func rotateIfNeeded() {
        let stamp = SpoolWriter.dayStamp()
        if stamp == currentStamp, handle != nil { return }
        try? handle?.close()
        let file = spoolDir.appendingPathComponent("events-\(stamp).ndjson")
        if !FileManager.default.fileExists(atPath: file.path) {
            FileManager.default.createFile(
                atPath: file.path, contents: nil,
                attributes: [.posixPermissions: 0o600])
        }
        handle = try? FileHandle(forWritingTo: file)
        handle?.seekToEndOfFile()
        currentStamp = stamp
    }

    private static func dayStamp() -> String {
        let f = DateFormatter()
        f.dateFormat = "yyyyMMdd"
        f.timeZone = TimeZone.current
        return f.string(from: Date())
    }
}
