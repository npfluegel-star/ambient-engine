import CryptoKit
import Foundation

/// Encrypts spool lines with AES-GCM using the shared `spool.key` (created by
/// the brain). Emits base64(nonce|ciphertext|tag), which the brain decrypts.
/// If the key isn't present yet, callers fall back to plaintext (the brain
/// reads both), and we pick the key up on the next write.
final class SpoolCrypto {
    private var key: SymmetricKey?
    private let url: URL

    init() {
        url = SpoolWriter.resolveDataDir().appendingPathComponent("spool.key")
        load()
    }

    var hasKey: Bool { key != nil }

    func reloadIfNeeded() {
        if key == nil { load() }
    }

    private func load() {
        if let data = try? Data(contentsOf: url), data.count == 32 {
            key = SymmetricKey(data: data)
        }
    }

    /// base64(nonce|ct|tag) for a plaintext JSON line, or nil if no key yet.
    func encrypt(_ plaintext: Data) -> Data? {
        guard let key,
              let sealed = try? AES.GCM.seal(plaintext, using: key),
              let combined = sealed.combined
        else { return nil }
        return Data(combined.base64EncodedString().utf8)
    }
}
