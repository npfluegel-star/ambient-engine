import Foundation

/// Agent-side redaction — mirrors the brain's `ingest/redact.py` so raw secrets
/// never reach the spool on disk. The brain re-redacts as defense-in-depth.
enum Redactor {
    static let replacement = "[REDACTED]"

    private static func re(_ p: String) -> NSRegularExpression {
        try! NSRegularExpression(pattern: p)
    }

    // Secrets (always redacted).
    private static let privKey = re(#"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"#)
    private static let privKeyTrunc = re(#"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*"#)
    private static let urlCreds = re(#"([a-z][a-z0-9+.\-]*://)[^\s:@/]+:[^\s:@/]+@"#)
    private static let card = re(#"\b\d(?:[ -]?\d){12,18}\b"#)
    private static let secrets: [NSRegularExpression] = [
        re(#"\b\d{3}-\d{2}-\d{4}\b"#),                                  // SSN
        re(#"\bAKIA[0-9A-Z]{16}\b"#),
        re(#"\bsk-[A-Za-z0-9_\-]{20,}\b"#),
        re(#"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"#),
        re(#"\bgh[pousr]_[A-Za-z0-9]{20,}\b"#),
        re(#"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"#),  // JWT
        re(#"\b\d{12,}\b"#),                                            // long number
        re(#"\b[A-Za-z0-9_\-]{32,}\b"#),                               // opaque token
    ]
    // PII (redacted when pii == true).
    private static let pii: [NSRegularExpression] = [
        re(#"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"#),
        re(#"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b"#),                       // IBAN
        re(#"(?:\+?\d{1,2}[ .\-])?\(?\d{3}\)?[ .\-]\d{3}[ .\-]\d{4}"#),  // phone
    ]

    static func redact(_ text: String?, pii redactPII: Bool) -> String? {
        guard var s = text, !s.isEmpty else { return text }
        s = replaceAll(privKey, s, template: replacement)
        s = replaceAll(privKeyTrunc, s, template: replacement)
        s = replaceAll(urlCreds, s, template: "$1\(replacement)@")
        s = redactCards(s)
        for r in secrets { s = replaceAll(r, s, template: replacement) }
        if redactPII {
            for r in pii { s = replaceAll(r, s, template: replacement) }
        }
        return s
    }

    private static func replaceAll(_ r: NSRegularExpression, _ s: String,
                                   template: String) -> String {
        let range = NSRange(s.startIndex..., in: s)
        return r.stringByReplacingMatches(in: s, range: range, withTemplate: template)
    }

    /// Replace only Luhn-valid card numbers (separators allowed).
    private static func redactCards(_ s: String) -> String {
        let ns = s as NSString
        var result = s
        let matches = card.matches(in: s, range: NSRange(location: 0, length: ns.length))
        for m in matches.reversed() {
            let token = ns.substring(with: m.range)
            if luhnValid(token), let r = Range(m.range, in: result) {
                result.replaceSubrange(r, with: replacement)
            }
        }
        return result
    }

    private static func luhnValid(_ token: String) -> Bool {
        let digits = token.compactMap { $0.wholeNumberValue }
        guard (13...19).contains(digits.count) else { return false }
        var sum = 0
        let parity = digits.count % 2
        for (i, d) in digits.enumerated() {
            var x = d
            if i % 2 == parity { x *= 2; if x > 9 { x -= 9 } }
            sum += x
        }
        return sum % 10 == 0
    }
}
