import AppKit
import Foundation

/// Coordinates capture → spool. Holds the watchers for the process lifetime.
final class Agent {
    private let spool = SpoolWriter()
    private let settings: Settings
    private let dwell = DwellTracker()

    init(settings: Settings) {
        self.settings = settings
    }
    private lazy var focus = FocusWatcher { [weak self] app in
        self?.handleActivation(app)
    }
    private lazy var idle = IdleWatcher { [weak self] type in
        self?.emitState(type)
    }
    private lazy var keystroke = KeystrokeWatcher { [weak self] text, ctx in
        self?.emitKeystroke(text, ctx)
    }
    private lazy var screen = ScreenWatcher(
        allow: { [weak self] bundle, title in
            self?.settings.contentAllowed(bundle: bundle, title: title) ?? true
        }
    ) { [weak self] text, app, appName, title in
        self?.emitScreen(text, app, appName, title)
    }
    private lazy var calendar = CalendarWatcher(
        enabled: { [weak self] in self?.settings.captureCalendar ?? false }
    ) { [weak self] rec in
        self?.spool.write(rec)
    }

    func start() {
        // One-time, non-blocking AX nudge so window titles can be read.
        if !TCCFlow.isAXTrusted() {
            FileHandle.standardError.write(Data(
                "ambient-agent: Accessibility not granted — window titles will be null. Prompting…\n"
                    .utf8))
            TCCFlow.promptForAX()
        }
        settings.start()
        focus.start()
        idle.start()
        keystroke.start()
        screen.start()
        calendar.start()
        FileHandle.standardError.write(Data("ambient-agent: capture started\n".utf8))
    }

    private func handleActivation(_ app: NSRunningApplication) {
        let bundle = app.bundleIdentifier
        // Ignore repeat activations of the same app (NSWorkspace can re-fire).
        if bundle != nil, bundle == dwell.currentBundleID { return }
        if settings.isPaused { return }  // paused = capture nothing

        let (prev, dwellSeconds) = dwell.switchTo(app)
        // Content (title/keystrokes) only when the app is allowed AND the title
        // isn't sensitive; otherwise just coarse focus timing.
        let appOK = settings.appAllowed(bundle)
        let rawTitle = appOK
            ? WindowTitleResolver.frontWindowTitle(pid: app.processIdentifier)
            : nil
        let contentOK = appOK && !settings.titleSensitive(rawTitle)
        let title = contentOK ? settings.redacted(rawTitle) : nil
        let event = Event(
            type: .focusSwitch,
            app: bundle,
            appName: app.localizedName,
            windowTitle: title,
            dwellSeconds: dwellSeconds,
            prevApp: prev
        )
        spool.write(event)
        keystroke.setContext(app: bundle, appName: app.localizedName,
                             title: title, capturing: contentOK)
    }

    private func emitState(_ type: EventType) {
        if type == .activeTick {
            if settings.isPaused { return }  // don't record activity while paused
            guard let app = NSWorkspace.shared.frontmostApplication else { return }
            spool.write(Event(type: .activeTick, app: app.bundleIdentifier,
                              appName: app.localizedName))  // content-free marker
            return
        }
        spool.write(Event(type: type, isIdle: type == .idle))
    }

    private func emitKeystroke(_ text: String, _ ctx: KeystrokeWatcher.Context) {
        spool.write(Event(
            type: .keystroke, app: ctx.app, appName: ctx.appName,
            windowTitle: settings.redacted(ctx.title),
            text: settings.redacted(text)))
    }

    private func emitScreen(_ text: String, _ app: String?, _ appName: String?,
                            _ title: String?) {
        let capped = text.count > 8000 ? String(text.prefix(8000)) : text
        spool.write(Event(
            type: .screenOCR, app: app, appName: appName,
            windowTitle: settings.redacted(title),
            text: settings.redacted(capped)))
    }
}

/// App delegate: starts capture + the menubar surface as an accessory app
/// (no Dock icon).
final class AppDelegate: NSObject, NSApplicationDelegate {
    private let settings = Settings()
    private lazy var agent = Agent(settings: settings)
    private lazy var menubar = MenubarController(settings: settings)
    private lazy var hotkey = HotkeyManager { [weak self] in self?.togglePause() }

    func applicationDidFinishLaunching(_ notification: Notification) {
        agent.start()
        menubar.start()
        hotkey.start()
    }

    private func togglePause() {
        settings.setPaused(!settings.isPaused)
        menubar.reflectState()
        Notifier.notify(
            title: "Ambient",
            message: settings.isPaused ? "Capture paused (⌃⌥⌘P)."
                                       : "Capture resumed (⌃⌥⌘P).")
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)  // menubar-only, no Dock icon
app.run()
