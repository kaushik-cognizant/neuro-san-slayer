"""The Spire Coach overlay panel.

A borderless NSPanel that floats above Slay the Spire 2, triggered by a global
hotkey. Screenshots are captured before the panel appears, so the coach always
sees the game rather than the overlay.
"""

import logging
import os
import signal
import threading
from typing import Optional

import AppKit
import objc
import Quartz
from Foundation import NSMakeRect
from Foundation import NSObject

from overlay.capture import CaptureError
from overlay.capture import capture_game
from overlay.capture import find_game_window
from overlay.client import SpireClient
from overlay.client import sly_data_for
from overlay.hotkey import HotkeyManager
from overlay.hotkey import pretty_hotkey

LOGGER = logging.getLogger(__name__)

PANEL_WIDTH = 660.0
PANEL_HEIGHT = 440.0
MARGIN = 16.0
HEADER_HEIGHT = 22.0
INPUT_HEIGHT = 28.0
FOOTER_HEIGHT = 16.0
CORNER_RADIUS = 14.0

KEY_ESCAPE = 53
KEY_R = 15
KEY_K = 40

DEFAULT_HOTKEY = "option+space"
PLACEHOLDER = "What should I play this turn?"
HINT = "{hotkey} hide · return ask · ⌘R check view · ⌘K clear"

# A game that takes the display exclusively (Steam launches Slay the Spire 2
# fullscreen by default) puts its window at the shielding level, which is far
# above NSScreenSaverWindowLevel -- anything lower is drawn behind the game.
PANEL_LEVEL = Quartz.CGShieldingWindowLevel()


class SpirePanel(AppKit.NSPanel):
    """Borderless panel that is still allowed to take keyboard focus."""

    def canBecomeKeyWindow(self) -> bool:  # noqa: N802 - Cocoa naming
        return True

    def canBecomeMainWindow(self) -> bool:  # noqa: N802 - Cocoa naming
        return False


class OverlayController(NSObject):
    """Owns the panel, the hotkey, and the conversation with the agent network."""

    # objc.python_method marks helpers that are plain Python, not Cocoa selectors.

    def initWithClient_hotkey_(self, client: SpireClient, hotkey: str):  # noqa: N802
        self = objc.super(OverlayController, self).init()
        if self is None:
            return None

        self.client = client
        self.hotkey_spec = hotkey
        self.hotkeys = HotkeyManager()
        self.busy = False
        self.monitor = None
        # Whoever had the keyboard when the panel came up, so esc can give it back.
        self.previous_app = None
        # The conversation so far. Each entry is either an exchange or a notice.
        self.turns: list = []

        self._build_panel()
        self._register_hotkey()
        return self

    # ------------------------------------------------------------------ UI

    @objc.python_method
    def _build_panel(self) -> None:
        screen = AppKit.NSScreen.mainScreen().frame()
        origin_x = (screen.size.width - PANEL_WIDTH) / 2.0
        origin_y = (screen.size.height - PANEL_HEIGHT) / 2.0

        style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
        panel = SpirePanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(origin_x, origin_y, PANEL_WIDTH, PANEL_HEIGHT),
            style,
            AppKit.NSBackingStoreBuffered,
            False,
        )

        # Float above a fullscreen Godot window and follow the player across Spaces.
        panel.setLevel_(PANEL_LEVEL)
        panel.setCollectionBehavior_(
            AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
            | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
            | AppKit.NSWindowCollectionBehaviorStationary
        )
        panel.setOpaque_(False)
        panel.setBackgroundColor_(AppKit.NSColor.clearColor())
        panel.setHasShadow_(True)
        panel.setMovableByWindowBackground_(True)
        panel.setHidesOnDeactivate_(False)
        panel.setReleasedWhenClosed_(False)

        blur = AppKit.NSVisualEffectView.alloc().initWithFrame_(
            NSMakeRect(0, 0, PANEL_WIDTH, PANEL_HEIGHT)
        )
        blur.setMaterial_(AppKit.NSVisualEffectMaterialHUDWindow)
        blur.setBlendingMode_(AppKit.NSVisualEffectBlendingModeBehindWindow)
        blur.setState_(AppKit.NSVisualEffectStateActive)
        blur.setWantsLayer_(True)
        blur.layer().setCornerRadius_(CORNER_RADIUS)
        blur.layer().setMasksToBounds_(True)
        panel.setContentView_(blur)

        inner_width = PANEL_WIDTH - (2 * MARGIN)

        # --- header -------------------------------------------------------
        title_y = PANEL_HEIGHT - MARGIN - HEADER_HEIGHT
        title = self._label(NSMakeRect(MARGIN, title_y, 220, HEADER_HEIGHT), "🗡  Spire Coach")
        title.setFont_(AppKit.NSFont.boldSystemFontOfSize_(14))
        blur.addSubview_(title)

        self.status = self._label(
            NSMakeRect(MARGIN + 220, title_y, inner_width - 220, HEADER_HEIGHT), ""
        )
        self.status.setAlignment_(AppKit.NSTextAlignmentRight)
        self.status.setFont_(AppKit.NSFont.systemFontOfSize_(11))
        self.status.setTextColor_(AppKit.NSColor.secondaryLabelColor())
        blur.addSubview_(self.status)

        # --- input --------------------------------------------------------
        input_y = title_y - INPUT_HEIGHT - 10
        self.input = AppKit.NSTextField.alloc().initWithFrame_(
            NSMakeRect(MARGIN, input_y, inner_width, INPUT_HEIGHT)
        )
        self.input.setPlaceholderString_(PLACEHOLDER)
        self.input.setFont_(AppKit.NSFont.systemFontOfSize_(13))
        self.input.setBezelStyle_(AppKit.NSTextFieldRoundedBezel)
        self.input.setTarget_(self)
        self.input.setAction_("submit:")
        blur.addSubview_(self.input)

        # --- answer -------------------------------------------------------
        answer_y = MARGIN + FOOTER_HEIGHT + 6
        answer_height = input_y - answer_y - 10
        scroll = AppKit.NSScrollView.alloc().initWithFrame_(
            NSMakeRect(MARGIN, answer_y, inner_width, answer_height)
        )
        scroll.setHasVerticalScroller_(True)
        scroll.setDrawsBackground_(False)
        scroll.setBorderType_(AppKit.NSNoBorder)

        self.answer = AppKit.NSTextView.alloc().initWithFrame_(
            NSMakeRect(0, 0, inner_width, answer_height)
        )
        self.answer.setEditable_(False)
        self.answer.setSelectable_(True)
        self.answer.setDrawsBackground_(False)
        self.answer.setTextColor_(AppKit.NSColor.labelColor())
        self.answer.setFont_(AppKit.NSFont.systemFontOfSize_(13))
        self.answer.setTextContainerInset_(AppKit.NSMakeSize(2, 4))
        self.answer.setAutoresizingMask_(AppKit.NSViewWidthSizable)
        # A text view inside a scroll view has to be told it may grow downwards.
        # Without this it stays at its initial frame height and long content is
        # clipped rather than scrolled -- which only became visible once the
        # panel started holding more than one answer.
        self.answer.setVerticallyResizable_(True)
        self.answer.setHorizontallyResizable_(False)
        self.answer.setMinSize_(AppKit.NSMakeSize(0.0, answer_height))
        self.answer.setMaxSize_(AppKit.NSMakeSize(1.0e7, 1.0e7))
        self.answer.textContainer().setContainerSize_(AppKit.NSMakeSize(inner_width, 1.0e7))
        self.answer.textContainer().setWidthTracksTextView_(True)
        scroll.setDocumentView_(self.answer)
        blur.addSubview_(scroll)

        # --- footer -------------------------------------------------------
        # Spell out the live hotkey -- SPIRE_HOTKEY in .env overrides the default,
        # and a panel that advertises the wrong key is worse than no hint at all.
        hint = self._label(
            NSMakeRect(MARGIN, MARGIN - 2, inner_width, FOOTER_HEIGHT),
            HINT.format(hotkey=pretty_hotkey(self.hotkey_spec)),
        )
        hint.setFont_(AppKit.NSFont.systemFontOfSize_(10))
        hint.setTextColor_(AppKit.NSColor.tertiaryLabelColor())
        hint.setAlignment_(AppKit.NSTextAlignmentRight)
        blur.addSubview_(hint)

        self.panel = panel

    @objc.python_method
    def _label(self, frame, text: str) -> AppKit.NSTextField:
        """A non-interactive text label."""
        label = AppKit.NSTextField.alloc().initWithFrame_(frame)
        label.setStringValue_(text)
        label.setBezeled_(False)
        label.setDrawsBackground_(False)
        label.setEditable_(False)
        label.setSelectable_(False)
        return label

    # -------------------------------------------------------------- hotkeys

    @objc.python_method
    def _register_hotkey(self) -> None:
        try:
            self.hotkeys.register(self.hotkey_spec, self._on_hotkey)
        except (OSError, ValueError) as error:
            LOGGER.error("Global hotkey unavailable: %s", error)
            print(f"\n  !  Could not bind {self.hotkey_spec!r}: {error}")
            print("     Set SPIRE_HOTKEY to something else and restart.\n")

        # Local monitor handles keys while the panel itself has focus.
        def local(event):
            if not self.panel.isVisible():
                return event
            modifiers = event.modifierFlags()
            if event.keyCode() == KEY_ESCAPE:
                self.hide()
                return None
            if event.keyCode() == KEY_R and (modifiers & AppKit.NSEventModifierFlagCommand):
                self.recapture()
                return None
            if event.keyCode() == KEY_K and (modifiers & AppKit.NSEventModifierFlagCommand):
                self.clear()
                return None
            return event

        self.monitor = AppKit.NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            AppKit.NSEventMaskKeyDown, local
        )

    @objc.python_method
    def _on_hotkey(self) -> None:
        if self.panel.isVisible():
            self.hide()
        else:
            self.show()

    # ---------------------------------------------------------------- state

    @objc.python_method
    def show(self) -> None:
        """Bring the panel up. The screen is captured per question, not here."""
        self.previous_app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        self._raise()
        self._report_target()

    @objc.python_method
    def hide(self) -> None:
        """Dismiss the panel and hand the keyboard back to the game."""
        self.panel.orderOut_(None)

        # Reactivating the game directly is more reliable than NSApp.hide_(),
        # which leaves the whole app hidden -- and a hidden app cannot order its
        # windows back on screen, so the next hotkey press would do nothing.
        previous, self.previous_app = self.previous_app, None
        if previous is not None and not previous.isTerminated():
            previous.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
        else:
            AppKit.NSApp.deactivate()

    @objc.python_method
    def recapture(self) -> None:
        """Capture now and report what was seen.

        Every question captures on its own, so this is a sanity check -- useful
        when the game is on another display or Space and you want to confirm the
        coach can see it before typing.
        """
        threading.Thread(target=self._preview, daemon=True).start()

    @objc.python_method
    def _preview(self) -> None:
        """Runs off the main thread: capture once and report the source."""
        self._set_status("reading the screen...")
        try:
            _, _, source = self._capture()
            self._set_status(f"read {source}")
        except Exception as error:
            LOGGER.warning("Preview capture failed: %s", error)
            self._set_status("capture failed")
            self._note(str(error))

    @objc.python_method
    def _report_target(self) -> None:
        """Say what the next capture will target, without paying for a capture."""
        window = find_game_window()
        if window:
            self._set_status(f"{window['owner']} {window['width']}x{window['height']}")
        else:
            self._set_status("game not running — will read the main display")

    @objc.python_method
    def _raise(self) -> None:
        """Put the panel on screen, in front, with the caret in the input field."""
        self._move_to_game_screen()

        # An accessory app that has hidden itself stays invisible no matter how
        # many times its windows are ordered front, so undo that first.
        if AppKit.NSApp.isHidden():
            AppKit.NSApp.unhide_(None)
        AppKit.NSApp.activateIgnoringOtherApps_(True)
        self.panel.orderFrontRegardless()
        self.panel.makeKeyWindow()
        self.panel.makeFirstResponder_(self.input)

    @objc.python_method
    def shutdown(self) -> None:
        """Release the global hotkey and the event monitor before exiting."""
        try:
            self.hotkeys.unregister_all()
        except Exception:  # nothing here should be able to block a quit
            LOGGER.debug("Hotkey cleanup failed", exc_info=True)
        if self.monitor is not None:
            AppKit.NSEvent.removeMonitor_(self.monitor)
            self.monitor = None
        self.panel.orderOut_(None)

    # ------------------------------------------------------------- placement

    @objc.python_method
    def _move_to_game_screen(self) -> None:
        """Centre the panel on whichever display the game is actually on.

        The panel is built once, long before the game launches, so its startup
        position is on whatever screen happened to be main back then. With the
        game fullscreen on a second monitor that puts the panel on the *other*
        display, which looks exactly like the hotkey doing nothing.
        """
        screen = self._game_screen()
        if screen is None:
            return

        frame = screen.frame()
        # Leave a dragged panel where the player put it, as long as it is still
        # on the right display.
        if AppKit.NSPointInRect(self.panel.frame().origin, frame):
            return

        self.panel.setFrameOrigin_(
            AppKit.NSMakePoint(
                frame.origin.x + ((frame.size.width - PANEL_WIDTH) / 2.0),
                frame.origin.y + ((frame.size.height - PANEL_HEIGHT) / 2.0),
            )
        )

    @objc.python_method
    def _game_screen(self):
        """The NSScreen showing Slay the Spire 2, or None to leave the panel be."""
        try:
            window = find_game_window()
        except Exception:  # a placement nicety must never block the overlay
            LOGGER.debug("Could not locate the game window for placement", exc_info=True)
            return None
        if window is None:
            return None

        screens = list(AppKit.NSScreen.screens())
        if not screens:
            return None

        # CGWindow bounds are top-left origin; NSScreen frames are bottom-left
        # origin measured off the primary display, so flip through its top edge.
        primary = next(
            (s for s in screens if s.frame().origin.x == 0 and s.frame().origin.y == 0),
            screens[0],
        )
        flip = AppKit.NSMaxY(primary.frame())
        centre = AppKit.NSMakePoint(
            window["x"] + (window["width"] / 2.0),
            flip - (window["y"] + (window["height"] / 2.0)),
        )

        for screen in screens:
            if AppKit.NSPointInRect(centre, screen.frame()):
                return screen
        return None

    @objc.python_method
    def _capture(self):
        """Capture the game. Safe to call with the panel on screen.

        A window-targeted grab ignores anything layered above the game, so the
        panel does not end up in its own screenshot. The whole-display fallback
        has no such protection, so the panel is pulled off screen for it.
        """
        targeted = find_game_window() is not None
        if not targeted:
            self._on_main_and_wait(lambda: self.panel.orderOut_(None))
        try:
            return capture_game()
        finally:
            if not targeted:
                self._on_main_and_wait(self._raise)

    @objc.python_method
    def _on_main_and_wait(self, block, timeout: float = 3.0) -> None:
        """Run a block on the main thread and block until it has finished."""
        done = threading.Event()

        def wrapped():
            try:
                block()
            finally:
                done.set()

        self._on_main(wrapped)
        done.wait(timeout)

    # --------------------------------------------------------------- actions

    def submit_(self, _sender) -> None:  # noqa: N802 - Cocoa action
        """Send the typed question to the agent network."""
        question = str(self.input.stringValue()).strip()
        if not question or self.busy:
            return

        self.busy = True
        self.input.setStringValue_("")
        self._set_status("reading the screen...")

        # Show the question immediately with its answer still pending, so the
        # panel reflects what was asked during the ~50s the network takes.
        turn = {"kind": "ask", "question": question, "answer": None, "ok": True}
        self.turns.append(turn)
        self._render()

        threading.Thread(target=self._ask, args=(turn,), daemon=True).start()

    @objc.python_method
    def _ask(self, turn: dict) -> None:
        """Runs off the main thread; all UI updates hop back to the main queue."""
        # Capture per question, not per panel-open. Leaving the overlay up and
        # asking a second thing used to reuse the screenshot taken when it was
        # opened -- stale the moment you play a card.
        sly_data = None
        try:
            image_b64, media_type, source = self._capture()
            sly_data = sly_data_for(image_b64, media_type)
            self._set_status(f"read {source}")
        except CaptureError as error:
            self._note(str(error))
        except Exception as error:  # pillow / subprocess surprises
            LOGGER.exception("Capture failed")
            self._note(f"Could not capture the screen: {error}")

        answer = self.client.ask(turn["question"], sly_data=sly_data, on_progress=self._set_status)
        turn["answer"] = answer.text
        turn["ok"] = answer.ok
        self._render()
        self._set_status("" if answer.ok else "error")
        self.busy = False

    @objc.python_method
    def clear(self) -> None:
        """Drop the transcript and start the conversation over."""
        self.turns = []
        # Forget the server-side context too, or follow-ups would keep referring
        # to an exchange the player can no longer see.
        self.client.reset()
        self._render()
        self._set_status("cleared")

    # ------------------------------------------------------------ UI helpers

    @objc.python_method
    def _on_main(self, block) -> None:
        AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(block)

    @objc.python_method
    def _set_status(self, text: str) -> None:
        self._on_main(lambda: self.status.setStringValue_(text))

    @objc.python_method
    def _note(self, text: str) -> None:
        """Put a system notice into the transcript rather than replacing it."""
        self.turns.append({"kind": "note", "text": text})
        self._render()

    @objc.python_method
    def _render(self) -> None:
        """Rebuild the transcript and bring the newest exchange into view."""

        def update():
            body = AppKit.NSFont.systemFontOfSize_(13)
            verdict = AppKit.NSFont.boldSystemFontOfSize_(14)
            aside = AppKit.NSFont.systemFontOfSize_(12)
            dim = AppKit.NSColor.secondaryLabelColor()

            out = AppKit.NSMutableAttributedString.alloc().init()
            newest = 0
            for turn in self.turns:
                newest = out.length()

                if turn["kind"] == "note":
                    self._append(out, turn["text"] + "\n\n", aside, dim)
                    continue

                self._append(out, "› " + turn["question"] + "\n", aside, dim)

                answer = turn.get("answer")
                if answer is None:
                    self._append(out, "…\n\n", body, AppKit.NSColor.tertiaryLabelColor())
                    continue

                colour = (AppKit.NSColor.labelColor() if turn.get("ok", True)
                          else AppKit.NSColor.systemRedColor())
                # The agents lead with the verdict, so the first line is set
                # apart from the reasoning beneath it.
                head, _, rest = answer.partition("\n")
                self._append(out, head + "\n", verdict, colour)
                if rest:
                    self._append(out, rest + "\n", body, colour)
                self._append(out, "\n", body, colour)

            self.answer.textStorage().setAttributedString_(out)
            self._scroll_to(newest)

        self._on_main(update)

    @objc.python_method
    def _append(self, target, text: str, font, colour) -> None:
        """Append one run of text in a single font and colour."""
        piece = AppKit.NSMutableAttributedString.alloc().initWithString_(text)
        span = (0, len(text))
        piece.addAttribute_value_range_(AppKit.NSFontAttributeName, font, span)
        piece.addAttribute_value_range_(AppKit.NSForegroundColorAttributeName, colour, span)
        target.appendAttributedString_(piece)

    @objc.python_method
    def _scroll_to(self, offset: int) -> None:
        """Scroll so the character at `offset` sits at the top of the view.

        Scrolling to the newest question rather than to the bottom means the
        verdict line is the first thing on screen, instead of the tail of a long
        answer with the recommendation somewhere above it.
        """
        if not self.turns:
            self.answer.scrollPoint_(AppKit.NSMakePoint(0, 0))
            return

        layout = self.answer.layoutManager()
        glyphs = layout.glyphRangeForCharacterRange_actualCharacterRange_((offset, 1), None)[0]
        rect = layout.boundingRectForGlyphRange_inTextContainer_(glyphs, self.answer.textContainer())
        self.answer.scrollPoint_(AppKit.NSMakePoint(0, max(0.0, rect.origin.y)))


def run(hotkey: Optional[str] = None) -> None:
    """Start the overlay and block on the AppKit run loop."""
    hotkey = hotkey or os.environ.get("SPIRE_HOTKEY", DEFAULT_HOTKEY)

    app = AppKit.NSApplication.sharedApplication()
    # Accessory: no Dock icon, no menu bar, but still able to take focus.
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)

    client = SpireClient()
    controller = OverlayController.alloc().initWithClient_hotkey_(client, hotkey)

    print(
        f"  Spire Coach is running.  Press {pretty_hotkey(hotkey)} "
        f"({hotkey}) over the game to open it."
    )
    print(f"  Agent '{client.agent_name}' at {client.host}:{client.port}")
    if not client.is_up():
        print("  !  The neuro-san server is not answering yet — start it with `ns run`.")
    print("  Ctrl-C here to quit.\n")

    _install_signal_handling(controller)

    # Keep a reference so the controller is not collected out from under Cocoa.
    app.setDelegate_(controller)
    app.run()


def _install_signal_handling(controller: "OverlayController") -> None:
    """Make Ctrl-C actually quit.

    NSApplication.run() blocks inside Objective-C and never hands control back to
    the interpreter, so Python's SIGINT handler -- which only runs between
    bytecodes -- never fires and the process ignores Ctrl-C entirely. A cheap
    repeating timer calls into Python often enough for pending signals to be
    delivered; the handler then tears down and stops the run loop.
    """
    state = {"quitting": False}

    def quit_now(signum, _frame):
        if state["quitting"]:
            # Second Ctrl-C: stop asking nicely.
            os._exit(1)
        state["quitting"] = True
        # terminate_ exits without flushing, and stdout is block-buffered off a tty.
        print("\n  Quitting…", flush=True)
        controller.shutdown()
        AppKit.NSApp.terminate_(None)

    signal.signal(signal.SIGINT, quit_now)
    signal.signal(signal.SIGTERM, quit_now)

    # The block is Python, so entering it lets the interpreter run the handler above.
    controller.signal_pump = AppKit.NSTimer.scheduledTimerWithTimeInterval_repeats_block_(
        0.25, True, lambda _timer: None
    )
