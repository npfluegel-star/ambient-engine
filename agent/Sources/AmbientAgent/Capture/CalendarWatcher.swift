import EventKit
import Foundation

/// Reads the Mac's calendar via EventKit and emits structured `CalendarRecord`
/// events to the spool — local, no API, no admin. Covers every account synced to
/// macOS Calendar (Google, iCloud, Exchange…). Requires the one-time "Calendars"
/// permission. Noise calendars (birthdays/holidays) and all-day items are skipped.
///
/// All reading stays on-device; only the user's own meeting metadata is stored.
final class CalendarWatcher {
    private let store = EKEventStore()
    private let onEvent: (CalendarRecord) -> Void
    private let enabled: () -> Bool
    private let interval: TimeInterval
    private var timer: Timer?
    private var observer: NSObjectProtocol?

    init(interval: TimeInterval = 300,
         enabled: @escaping () -> Bool = { true },
         onEvent: @escaping (CalendarRecord) -> Void) {
        self.interval = interval
        self.enabled = enabled
        self.onEvent = onEvent
    }

    private func log(_ s: String) {
        FileHandle.standardError.write(Data("ambient-agent: \(s)\n".utf8))
    }

    func start() {
        requestAccess { [weak self] granted in
            guard let self else { return }
            self.log("calendar access granted=\(granted)")
            guard granted else { return }
            self.fetch()
            let t = Timer(timeInterval: self.interval, repeats: true) { [weak self] _ in
                self?.fetch()
            }
            RunLoop.main.add(t, forMode: .common)
            self.timer = t
            // Re-fetch promptly when the calendar changes.
            self.observer = NotificationCenter.default.addObserver(
                forName: .EKEventStoreChanged, object: self.store, queue: .main
            ) { [weak self] _ in self?.fetch() }
        }
    }

    /// requestFullAccessToEvents is a no-op callback(true) when already granted,
    /// prompts once when undetermined, and returns false when denied — so we can
    /// call it unconditionally without inspecting the (OS-version-varying) status.
    private func requestAccess(_ done: @escaping (Bool) -> Void) {
        if #available(macOS 14.0, *) {
            store.requestFullAccessToEvents { ok, _ in
                DispatchQueue.main.async { done(ok) }
            }
        } else {
            store.requestAccess(to: .event) { ok, _ in
                DispatchQueue.main.async { done(ok) }
            }
        }
    }

    private func fetch() {
        guard enabled() else { log("calendar fetch skipped (disabled/paused)"); return }
        let cals = store.calendars(for: .event).filter { Self.include($0) }
        guard !cals.isEmpty else { return }
        let now = Date()
        let pred = store.predicateForEvents(
            withStart: now.addingTimeInterval(-30 * 86400),  // last 30 days
            end: now.addingTimeInterval(45 * 86400),         // next 45 days
            calendars: cals)
        var emitted = 0
        for ev in store.events(matching: pred) where !ev.isAllDay {
            guard let start = ev.startDate else { continue }
            let eid = ev.eventIdentifier ?? ev.calendarItemIdentifier
            let id = "eventkit:\(eid):\(Int(start.timeIntervalSince1970))"
            let attendees = (ev.attendees ?? []).compactMap(Self.email)
            onEvent(CalendarRecord(
                id: id, title: ev.title, start: start, end: ev.endDate,
                attendees: attendees,
                organizer: ev.organizer.flatMap(Self.email),
                location: ev.location,
                bodyPreview: ev.notes.map { String($0.prefix(300)) }))
            emitted += 1
        }
        log("calendar fetch: \(cals.count) calendars, \(emitted) events")
    }

    /// Skip birthday/holiday/Siri-suggestion calendars — pure noise for context.
    private static func include(_ cal: EKCalendar) -> Bool {
        if cal.type == .birthday { return false }
        let t = cal.title.lowercased()
        return !["holiday", "birthday", "siri"].contains { t.contains($0) }
    }

    private static func email(_ p: EKParticipant) -> String? {
        let s = p.url.absoluteString
        if s.hasPrefix("mailto:") { return String(s.dropFirst("mailto:".count)) }
        return p.name
    }
}
