import AppKit
import Carbon.HIToolbox

/// System-wide hotkey (default ⌃⌥⌘P) via Carbon RegisterEventHotKey — works from
/// any app and needs no extra permission. Used to toggle capture pause.
final class HotkeyManager {
    private let onTrigger: () -> Void
    private let keyCode: UInt32
    private let modifiers: UInt32
    private var hotKeyRef: EventHotKeyRef?
    private var handlerRef: EventHandlerRef?

    init(keyCode: UInt32 = UInt32(kVK_ANSI_P),
         modifiers: UInt32 = UInt32(controlKey | optionKey | cmdKey),
         onTrigger: @escaping () -> Void) {
        self.keyCode = keyCode
        self.modifiers = modifiers
        self.onTrigger = onTrigger
    }

    func start() {
        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard),
                                 eventKind: OSType(kEventHotKeyPressed))
        let selfPtr = Unmanaged.passUnretained(self).toOpaque()
        InstallEventHandler(GetApplicationEventTarget(), { _, _, userData in
            if let userData {
                Unmanaged<HotkeyManager>.fromOpaque(userData)
                    .takeUnretainedValue().onTrigger()
            }
            return noErr
        }, 1, &spec, selfPtr, &handlerRef)

        let id = EventHotKeyID(signature: OSType(0x414D4250), id: 1)  // 'AMBP'
        RegisterEventHotKey(keyCode, modifiers, id, GetApplicationEventTarget(),
                            0, &hotKeyRef)
    }

    func stop() {
        if let hotKeyRef { UnregisterEventHotKey(hotKeyRef) }
        if let handlerRef { RemoveEventHandler(handlerRef) }
    }
}
