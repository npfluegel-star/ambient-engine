import AppKit
import Foundation

/// Menubar surface: polls the brain for catches, notifies on new ones, and on
/// click hands the catch off to Claude (marks it acted, copies the suggested
/// prompt, brings Claude forward). Runs entirely on the main thread.
final class MenubarController: NSObject {
    private let client = BrainClient()
    private let settings: Settings
    private var statusItem: NSStatusItem?
    private var timer: Timer?
    private var catches: [CatchSummary] = []
    private var seen = Set<String>()
    private lazy var notifs = NotificationManager(
        onOpen: { [weak self] id in self?.openCatch(id: id) },
        onGrade: { [weak self] id, verdict, note in
            self?.gradeByID(id, verdict: verdict, note: note) })

    init(settings: Settings) {
        self.settings = settings
    }

    func start() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.toolTip = "Ambient"
        item.button?.image = nil
        statusItem = item
        updateIcon()
        item.isVisible = true
        rebuildMenu()
        let diag = "ambient-agent: menubar status item created "
            + "(button=\(item.button != nil), title=\(item.button?.title ?? "nil"))\n"
        FileHandle.standardError.write(Data(diag.utf8))

        _ = notifs  // register notification categories + request authorization
        let t = Timer(timeInterval: 5, repeats: true) { [weak self] _ in self?.poll() }
        RunLoop.main.add(t, forMode: .common)
        timer = t
        poll()
    }

    private func poll() {
        client.newCatches { [weak self] list in
            DispatchQueue.main.async { self?.apply(list) }
        }
    }

    private func apply(_ list: [CatchSummary]) {
        // Notify for any catch we haven't seen before — actionable banner with
        // Open · 👍 · 👎(+note).
        for c in list where !seen.contains(c.catch_id) {
            seen.insert(c.catch_id)
            // Quiet the pings for catches the twin scores low; they still appear in
            // the menu (never hidden). Unscored (twin down) → notify as before.
            if (c.relevance ?? 1.0) >= 0.5 {
                notifs.post(catchID: c.catch_id, headline: c.headline ?? "New context")
            }
        }
        // Only rebuild when the catch set actually changes, so a 5s poll never
        // rebuilds the menu mid-click (keeps it snappy to open).
        let changed = list.map { $0.catch_id } != catches.map { $0.catch_id }
        catches = list
        updateIcon()  // reflect pause toggled via CLI
        if changed { rebuildMenu() }
    }

    private func rebuildMenu() {
        let menu = NSMenu()
        menu.addItem(header("Ambient"))
        menu.addItem(.separator())
        if catches.isEmpty {
            let none = NSMenuItem(title: "No new catches", action: nil, keyEquivalent: "")
            none.isEnabled = false
            menu.addItem(none)
        } else {
            for (i, c) in catches.enumerated() {
                let item = NSMenuItem(title: c.headline ?? "Context",
                                      action: nil, keyEquivalent: "")
                let sub = NSMenu()
                for (title, sel) in [("Open in Claude", #selector(openCatch(_:)))] {
                    let m = NSMenuItem(title: title, action: sel, keyEquivalent: "")
                    m.target = self; m.tag = i; sub.addItem(m)
                }
                sub.addItem(.separator())
                let up = NSMenuItem(title: "👍 Useful",
                                    action: #selector(gradeUp(_:)), keyEquivalent: "")
                up.target = self; up.tag = i; sub.addItem(up)
                let down = NSMenuItem(title: "👎 Not useful…",
                                      action: #selector(gradeDown(_:)), keyEquivalent: "")
                down.target = self; down.tag = i; sub.addItem(down)
                item.submenu = sub
                menu.addItem(item)
            }
        }
        menu.addItem(.separator())

        // Privacy controls.
        let pause = NSMenuItem(
            title: settings.isPaused ? "Resume capture" : "Pause capture",
            action: #selector(togglePause), keyEquivalent: "p")
        pause.target = self
        menu.addItem(pause)
        let exclude = NSMenuItem(title: "Exclude current app",
                                 action: #selector(excludeCurrentApp), keyEquivalent: "")
        exclude.target = self
        menu.addItem(exclude)
        let wipe = NSMenuItem(title: "Wipe all data…", action: #selector(wipeData),
                              keyEquivalent: "")
        wipe.target = self
        menu.addItem(wipe)

        menu.addItem(.separator())
        let status = NSMenuItem(title: "Status…", action: #selector(showStatus),
                                keyEquivalent: "")
        status.target = self
        menu.addItem(status)
        let refresh = NSMenuItem(title: "Refresh", action: #selector(refresh),
                                 keyEquivalent: "r")
        refresh.target = self
        menu.addItem(refresh)
        let quit = NSMenuItem(title: "Quit Ambient", action: #selector(quit),
                              keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
        statusItem?.menu = menu
    }

    /// Refresh icon + menu after an external state change (e.g. the hotkey).
    func reflectState() {
        updateIcon()
        rebuildMenu()
    }

    private func updateIcon() {
        statusItem?.button?.title = settings.isPaused ? "◌" : "◐"
    }

    @objc private func togglePause() {
        settings.setPaused(!settings.isPaused)
        updateIcon()
        rebuildMenu()
        Notifier.notify(title: "Ambient",
                        message: settings.isPaused ? "Capture paused." : "Capture resumed.")
    }

    @objc private func excludeCurrentApp() {
        guard let bundle = NSWorkspace.shared.frontmostApplication?.bundleIdentifier
        else { return }
        settings.addToDenylist(bundle)
        Notifier.notify(title: "Ambient", message: "Excluded \(bundle) from capture.")
    }

    @objc private func showStatus() {
        client.status { s in
            guard let s else { return }
            let ev = (s["events"] as? [String: Any])?["total"] as? Int ?? 0
            let ollama = (s["ollama"] as? [String: Any])?["available"] as? Bool ?? false
            let enc = (s["store"] as? [String: Any])?["encrypted"] as? Bool ?? false
            DispatchQueue.main.async {
                Notifier.notify(
                    title: "Ambient status",
                    message: "\(ev) events · Ollama \(ollama ? "up" : "off") · "
                        + "\(enc ? "encrypted" : "FileVault")")
            }
        }
    }

    private func header(_ s: String) -> NSMenuItem {
        let item = NSMenuItem(title: s, action: nil, keyEquivalent: "")
        item.isEnabled = false
        return item
    }

    @objc private func openCatch(_ sender: NSMenuItem) {
        guard sender.tag < catches.count else { return }
        openCatch(id: catches[sender.tag].catch_id)
    }

    /// Open a catch (menu or notification): mark acted, then load THIS exact catch in
    /// a Claude Code terminal — the CLI has the ambient MCP AND every claude.ai
    /// connector (Affinity, Gmail…), and takes the catch as an argument,
    /// so it's reliable for build AND deal/comms catches (no fragile desktop paste).
    private func openCatch(id: String) {
        // Hand off to /ambient (the feeder) so the click DRAFTS in voice + RECORDS on
        // approval (record_teacher_output / record_decision / grade_catch). Don't pre-mark
        // it 'acted' here — /ambient grades it from the user's real yes/no, so a dismissed catch
        // doesn't pollute the grade flywheel as 'useful'.
        let inner = "claude \\\"/ambient \(id)\\\""
        runOsascript("tell application \"Terminal\"\nactivate\n"
            + "do script \"\(inner)\"\nend tell")
        catches.removeAll { $0.catch_id == id }
        rebuildMenu()
    }

    private func runOsascript(_ script: String) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
        p.arguments = ["-e", script]
        try? p.run()
    }

    /// Grade a catch by id (from the notification's 👍/👎 actions).
    private func gradeByID(_ id: String, verdict: String, note: String?) {
        client.grade(catchID: id, verdict: verdict, note: note)
        catches.removeAll { $0.catch_id == id }
        DispatchQueue.main.async { self.rebuildMenu() }
    }

    @objc private func gradeUp(_ sender: NSMenuItem) {
        guard sender.tag < catches.count else { return }
        let c = catches[sender.tag]
        client.grade(catchID: c.catch_id, verdict: "up")
        Notifier.notify(title: "Ambient", message: "👍 Noted — more like this.")
        catches.remove(at: sender.tag)
        rebuildMenu()
    }

    @objc private func gradeDown(_ sender: NSMenuItem) {
        guard sender.tag < catches.count else { return }
        let c = catches[sender.tag]
        let alert = NSAlert()
        alert.messageText = "Why wasn't this useful?"
        alert.informativeText = c.headline ?? ""
        alert.addButton(withTitle: "Submit 👎")
        alert.addButton(withTitle: "Cancel")
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 280, height: 24))
        field.placeholderString = "optional — e.g. wrong timing, stale, not relevant"
        alert.accessoryView = field
        NSApp.activate(ignoringOtherApps: true)
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        client.grade(catchID: c.catch_id, verdict: "down", note: field.stringValue)
        Notifier.notify(title: "Ambient", message: "👎 Noted — I'll tune that down.")
        catches.remove(at: sender.tag)
        rebuildMenu()
    }

    @objc private func wipeData() {
        let alert = NSAlert()
        alert.messageText = "Wipe all Ambient data?"
        alert.informativeText = "This permanently erases all captured activity "
            + "(events, screen text, keystrokes, catches). Settings are kept."
        alert.alertStyle = .critical
        alert.addButton(withTitle: "Wipe")
        alert.addButton(withTitle: "Cancel")
        NSApp.activate(ignoringOtherApps: true)
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        client.wipe { ok in
            DispatchQueue.main.async {
                Notifier.notify(title: "Ambient",
                                message: ok ? "All captured data wiped."
                                            : "Wipe failed (brain unreachable).")
            }
        }
    }

    @objc private func refresh() { poll() }

    @objc private func quit() { NSApp.terminate(nil) }
}
