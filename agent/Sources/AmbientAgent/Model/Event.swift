import Foundation

/// Event types the catcher records. Mirrors `EVENT_TYPES` in the Python brain.
enum EventType: String, Codable {
    case focusSwitch = "focus_switch"
    case dwellTick = "dwell_tick"
    case idle
    case sleep
    case wake
    case keystroke
    case screenOCR = "screen_ocr"
    case activeTick = "active_tick"
}

/// One captured event. Serialised as a single JSON line into the spool.
/// Keys are snake_case to match `ambient.ingest.normalize`.
struct Event: Codable {
    let id: String
    let ts: String
    let type: EventType
    let app: String?
    let appName: String?
    let windowTitle: String?
    let text: String?
    let dwellSeconds: Int
    let prevApp: String?
    let isIdle: Bool
    let source: String
    let schemaV: Int

    enum CodingKeys: String, CodingKey {
        case id, ts, type, app, text, source
        case appName = "app_name"
        case windowTitle = "window_title"
        case dwellSeconds = "dwell_seconds"
        case prevApp = "prev_app"
        case isIdle = "is_idle"
        case schemaV = "schema_v"
    }

    init(
        type: EventType,
        app: String? = nil,
        appName: String? = nil,
        windowTitle: String? = nil,
        text: String? = nil,
        dwellSeconds: Int = 0,
        prevApp: String? = nil,
        isIdle: Bool = false,
        at date: Date = Date()
    ) {
        self.id = UUIDv7.string()
        self.ts = ISO8601.string(from: date)
        self.type = type
        self.app = app
        self.appName = appName
        self.windowTitle = windowTitle
        self.text = text
        self.dwellSeconds = dwellSeconds
        self.prevApp = prevApp
        self.isIdle = isIdle
        self.source = "agent"
        self.schemaV = 1
    }
}

/// One calendar event read from EventKit, written to the same spool. The brain's
/// tailer routes `type == "calendar_event"` records into the enrichments table.
struct CalendarRecord: Codable {
    let id: String          // "eventkit:<eventIdentifier>:<startEpoch>" — dedup key
    let ts: String
    let type: String
    let source: String
    let title: String?
    let start: String?
    let end: String?
    let attendees: [String]
    let organizer: String?
    let location: String?
    let bodyPreview: String?

    enum CodingKeys: String, CodingKey {
        case id, ts, type, source, title, start, end, attendees, organizer, location
        case bodyPreview = "body_preview"
    }

    init(id: String, title: String?, start: Date, end: Date?,
         attendees: [String], organizer: String?, location: String?,
         bodyPreview: String?, at date: Date = Date()) {
        self.id = id
        self.ts = ISO8601.string(from: date)
        self.type = "calendar_event"
        self.source = "eventkit"
        self.title = title
        self.start = ISO8601.string(from: start)
        self.end = end.map { ISO8601.string(from: $0) }
        self.attendees = attendees
        self.organizer = organizer
        self.location = location
        self.bodyPreview = bodyPreview
    }
}

/// ISO-8601 with timezone offset, e.g. "2026-06-24T10:42:01-07:00".
enum ISO8601 {
    private static let formatter: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withColonSeparatorInTimeZone]
        return f
    }()

    static func string(from date: Date) -> String { formatter.string(from: date) }
}

/// Minimal time-ordered UUIDv7 (48-bit ms timestamp + random) for dedup keys.
enum UUIDv7 {
    static func string() -> String {
        var bytes = [UInt8](repeating: 0, count: 16)
        let ms = UInt64(Date().timeIntervalSince1970 * 1000)
        bytes[0] = UInt8((ms >> 40) & 0xFF)
        bytes[1] = UInt8((ms >> 32) & 0xFF)
        bytes[2] = UInt8((ms >> 24) & 0xFF)
        bytes[3] = UInt8((ms >> 16) & 0xFF)
        bytes[4] = UInt8((ms >> 8) & 0xFF)
        bytes[5] = UInt8(ms & 0xFF)
        for i in 6..<16 { bytes[i] = UInt8.random(in: 0...255) }
        bytes[6] = (bytes[6] & 0x0F) | 0x70  // version 7
        bytes[8] = (bytes[8] & 0x3F) | 0x80  // variant
        func hex(_ range: Range<Int>) -> String {
            bytes[range].map { String(format: "%02x", $0) }.joined()
        }
        return [hex(0..<4), hex(4..<6), hex(6..<8), hex(8..<10), hex(10..<16)]
            .joined(separator: "-")
    }
}
