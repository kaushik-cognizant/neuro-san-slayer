"""System-wide hotkey registration for the Spire Coach overlay.

Uses Carbon's RegisterEventHotKey, which works while another app is focused and
needs no Accessibility or Input Monitoring permission -- important here, because
the whole point is to trigger while Slay the Spire 2 has the keyboard.
"""

import ctypes
import logging
from typing import Callable
from typing import Optional
from typing import Tuple

LOGGER = logging.getLogger(__name__)

_CARBON_PATH = "/System/Library/Frameworks/Carbon.framework/Carbon"

# Carbon modifier masks (Events.h).
CMD = 0x0100
SHIFT = 0x0200
OPTION = 0x0800
CONTROL = 0x1000

_MODIFIERS = {
    "cmd": CMD, "command": CMD, "meta": CMD, "super": CMD,
    "shift": SHIFT,
    "opt": OPTION, "option": OPTION, "alt": OPTION,
    "ctrl": CONTROL, "control": CONTROL,
}

# Virtual key codes (Events.h kVK_*).
_KEYS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26,
    "8": 28, "0": 29, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38,
    "k": 40, "n": 45, "m": 46,
    "return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53, "esc": 53,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}


def parse_hotkey(spec: str) -> Tuple[int, int]:
    """Turn "option+space" into (virtual key code, Carbon modifier mask)."""
    parts = [part.strip().lower() for part in spec.replace("-", "+").split("+") if part.strip()]
    if not parts:
        raise ValueError(f"Empty hotkey spec: {spec!r}")

    modifiers = 0
    key: Optional[int] = None
    for part in parts:
        if part in _MODIFIERS:
            modifiers |= _MODIFIERS[part]
        elif part in _KEYS:
            key = _KEYS[part]
        else:
            raise ValueError(f"Unknown hotkey component {part!r} in {spec!r}")

    if key is None:
        raise ValueError(f"Hotkey {spec!r} has modifiers but no key")
    return key, modifiers


# For display only -- the glyphs macOS itself uses in menus.
_GLYPHS = {
    "cmd": "\u2318", "command": "\u2318", "meta": "\u2318", "super": "\u2318",
    "shift": "\u21e7",
    "opt": "\u2325", "option": "\u2325", "alt": "\u2325",
    "ctrl": "\u2303", "control": "\u2303",
    "return": "\u21a9", "enter": "\u21a9", "tab": "\u21e5", "delete": "\u232b", "escape": "esc",
}
# Modifiers render in the canonical macOS order regardless of how they were typed.
_GLYPH_ORDER = ("\u2303", "\u2325", "\u21e7", "\u2318")


def pretty_hotkey(spec: str) -> str:
    """Render "cmd+shift+space" the way macOS would: "\u21e7\u2318Space".

    Falls back to the raw spec if it is not something parse_hotkey understands,
    so this is always safe to put in the UI.
    """
    try:
        parse_hotkey(spec)
    except ValueError:
        return spec

    parts = [part.strip().lower() for part in spec.replace("-", "+").split("+") if part.strip()]
    modifiers = [_GLYPHS[part] for part in parts if part in _MODIFIERS]
    modifiers.sort(key=_GLYPH_ORDER.index)

    key = next(part for part in parts if part in _KEYS)
    return "".join(modifiers) + _GLYPHS.get(key, key.title())


def _fourcc(code: str) -> int:
    """Pack a four-character Carbon constant into a UInt32."""
    return int.from_bytes(code.encode("ascii"), "big")


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


# OSStatus (*)(EventHandlerCallRef, EventRef, void *)
_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

_K_EVENT_CLASS_KEYBOARD = _fourcc("keyb")
_K_EVENT_HOTKEY_PRESSED = 5
# The hot key id rides on the event as its direct object -- '----', not 'hkid'.
# 'hkid' is the parameter *type*; using it as the name makes GetEventParameter
# fail with eventParameterNotFoundErr and the hotkey silently does nothing.
_K_EVENT_PARAM_DIRECT_OBJECT = _fourcc("----")
_TYPE_EVENT_HOTKEY_ID = _fourcc("hkid")
_NO_ERR = 0


class HotkeyManager:
    """Registers global hotkeys and dispatches them to Python callbacks.

    Requires a running AppKit run loop -- the Carbon application event target is
    pumped by NSApplication.
    """

    def __init__(self) -> None:
        self._carbon = ctypes.CDLL(_CARBON_PATH)
        self._callbacks: dict = {}
        self._refs: list = []
        self._next_id = 1
        self._installed = False
        # ctypes will garbage-collect the trampoline unless we hold it ourselves,
        # which would turn the first keypress into a hard crash.
        self._trampoline = _HANDLER(self._dispatch)
        self._configure_signatures()

    def _configure_signatures(self) -> None:
        carbon = self._carbon
        carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
        carbon.GetApplicationEventTarget.argtypes = []

        carbon.InstallEventHandler.restype = ctypes.c_int32
        carbon.InstallEventHandler.argtypes = [
            ctypes.c_void_p,             # EventTargetRef
            _HANDLER,                    # EventHandlerUPP
            ctypes.c_ulong,              # ItemCount -- 64-bit here is safe either way
            ctypes.POINTER(_EventTypeSpec),
            ctypes.c_void_p,             # userData
            ctypes.POINTER(ctypes.c_void_p),
        ]

        carbon.RegisterEventHotKey.restype = ctypes.c_int32
        carbon.RegisterEventHotKey.argtypes = [
            ctypes.c_uint32,             # hot key code
            ctypes.c_uint32,             # modifiers
            _EventHotKeyID,
            ctypes.c_void_p,             # EventTargetRef
            ctypes.c_uint32,             # OptionBits
            ctypes.POINTER(ctypes.c_void_p),
        ]

        carbon.UnregisterEventHotKey.restype = ctypes.c_int32
        carbon.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]

        carbon.GetEventParameter.restype = ctypes.c_int32
        carbon.GetEventParameter.argtypes = [
            ctypes.c_void_p,                 # EventRef
            ctypes.c_uint32,                 # EventParamName
            ctypes.c_uint32,                 # EventParamType
            ctypes.POINTER(ctypes.c_uint32),  # outActualType
            ctypes.c_ulong,                  # ByteCount inBufferSize -- 64-bit
            ctypes.POINTER(ctypes.c_ulong),  # ByteCount *outActualSize
            ctypes.c_void_p,                 # outData
        ]

    def _install(self) -> None:
        if self._installed:
            return
        spec = _EventTypeSpec(_K_EVENT_CLASS_KEYBOARD, _K_EVENT_HOTKEY_PRESSED)
        status = self._carbon.InstallEventHandler(
            self._carbon.GetApplicationEventTarget(),
            self._trampoline,
            ctypes.c_ulong(1),
            ctypes.byref(spec),
            None,
            None,
        )
        if status != _NO_ERR:
            raise OSError(f"InstallEventHandler failed with OSStatus {status}")
        self._installed = True

    def _dispatch(self, _call_ref, event, _user_data) -> int:
        """Carbon calls this on the main thread when a registered hotkey fires."""
        hotkey_id = _EventHotKeyID()
        status = self._carbon.GetEventParameter(
            event,
            ctypes.c_uint32(_K_EVENT_PARAM_DIRECT_OBJECT),
            ctypes.c_uint32(_TYPE_EVENT_HOTKEY_ID),
            None,
            ctypes.c_ulong(ctypes.sizeof(_EventHotKeyID)),
            None,
            ctypes.byref(hotkey_id),
        )
        if status != _NO_ERR:
            # Worth shouting about: this is the failure mode where every key
            # press is delivered and then quietly dropped.
            LOGGER.error("GetEventParameter failed with OSStatus %s; hotkey ignored", status)
            return _NO_ERR

        callback = self._callbacks.get(int(hotkey_id.id))
        if callback is not None:
            try:
                callback()
            except Exception:  # never let a Python error escape into Carbon
                LOGGER.exception("Hotkey callback raised")
        return _NO_ERR

    def register(self, spec: str, callback: Callable[[], None]) -> None:
        """Bind a hotkey such as "option+space" to a callback.

        :raises OSError: if the combination is already claimed by another app.
        """
        key_code, modifiers = parse_hotkey(spec)
        self._install()

        hotkey_id = _EventHotKeyID(_fourcc("SPCH"), self._next_id)
        ref = ctypes.c_void_p()
        status = self._carbon.RegisterEventHotKey(
            ctypes.c_uint32(key_code),
            ctypes.c_uint32(modifiers),
            hotkey_id,
            self._carbon.GetApplicationEventTarget(),
            ctypes.c_uint32(0),
            ctypes.byref(ref),
        )
        if status != _NO_ERR:
            raise OSError(
                f"Could not register {spec!r} (OSStatus {status}). "
                "Another application probably owns that combination."
            )

        self._callbacks[self._next_id] = callback
        self._refs.append(ref)
        self._next_id += 1
        LOGGER.info("Registered global hotkey %s", spec)

    def unregister_all(self) -> None:
        """Release every hotkey this manager registered."""
        for ref in self._refs:
            self._carbon.UnregisterEventHotKey(ref)
        self._refs.clear()
        self._callbacks.clear()
