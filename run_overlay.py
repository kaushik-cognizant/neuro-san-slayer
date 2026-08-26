#!/usr/bin/env python3
"""Spire Coach — an agentic Slay the Spire 2 overlay backed by neuro-san.

Usage:
    python run_overlay.py                 # start the overlay (default)
    python run_overlay.py --check         # verify permissions, game and server
    python run_overlay.py --capture out.png
    python run_overlay.py --run-state       # the deck, from the game's own save
    python run_overlay.py --ask "which card should I take?"
"""

import argparse
import base64
import logging
import sys

from dotenv import load_dotenv

load_dotenv()  # must run before anything reads SPIRE_* / NEURO_SAN_* settings


def cmd_check() -> int:
    """Report on every prerequisite the overlay needs."""
    from coded_tools.spire_coach.run_save import read_run_save
    from overlay.app import DEFAULT_HOTKEY, PANEL_LEVEL
    from overlay.capture import find_game_window, has_screen_permission
    from overlay.client import SpireClient
    from overlay.hotkey import HotkeyManager, parse_hotkey, pretty_hotkey
    import os

    ok = True
    print("\nSpire Coach — preflight\n" + "-" * 46)

    granted = has_screen_permission()
    print(f"  screen recording   {'granted' if granted else 'NOT GRANTED'}")
    if not granted:
        ok = False
        print("      -> System Settings > Privacy & Security >")
        print("         Screen & System Audio Recording > enable your terminal, then restart it.")

    window = find_game_window()
    if window:
        print(f"  slay the spire 2   running ({window['width']}x{window['height']})")
        # A game that took the display exclusively outranks the panel, which is
        # the one failure that looks exactly like a broken hotkey.
        if window["level"] >= PANEL_LEVEL:
            ok = False
            print(f"      -> the game window sits at level {window['level']}, at or above the")
            print(f"         overlay's {PANEL_LEVEL} — the panel will open behind it.")
            print("         Switch the game to windowed or borderless fullscreen.")
    else:
        print("  slay the spire 2   not running (the overlay will grab the main display)")

    spec = os.environ.get("SPIRE_HOTKEY", DEFAULT_HOTKEY)
    try:
        parse_hotkey(spec)
        manager = HotkeyManager()
        manager.register(spec, lambda: None)
        manager.unregister_all()
        print(f"  hotkey {pretty_hotkey(spec):<12} available ({spec})")
    except (OSError, ValueError) as error:
        ok = False
        print(f"  hotkey {spec!r:<12} UNAVAILABLE — {error}")

    save = read_run_save()
    if "error" in save:
        print("  run save           not found — deck advice falls back to the screenshot")
        print(f"      -> {save.get('message', '')}")
    else:
        age = save.get("age_seconds", -1)
        print(f"  run save           {save['character']} act {save['act']}, "
              f"{save['deck_size']} cards, {len(save['relics'])} relics ({age}s old)")
        if not save.get("schema_recognised"):
            print(f"      -> {save.get('note', '')}")

    client = SpireClient()
    if client.is_up():
        print(f"  neuro-san server   up ({client.host}:{client.port}, agent '{client.agent_name}')")
    else:
        ok = False
        print(f"  neuro-san server   DOWN — start it with `ns run`")

    print("-" * 46)
    print("  ready\n" if ok else "  not ready — fix the items above\n")
    return 0 if ok else 1


def cmd_capture(path: str) -> int:
    """Capture the game once and write it to disk, to eyeball what the model sees."""
    from overlay.capture import CaptureError, capture_game

    try:
        image_b64, _media_type, source = capture_game()
    except CaptureError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    data = base64.b64decode(image_b64)
    with open(path, "wb") as stream:
        stream.write(data)
    print(f"captured {source} -> {path} ({len(data) / 1024:.0f} KB)")
    return 0


def cmd_run_state() -> int:
    """Dump the run save exactly as the agents receive it."""
    import json

    from coded_tools.spire_coach.run_save import read_run_save

    state = read_run_save()
    print(json.dumps(state, indent=2))
    return 1 if "error" in state else 0


def cmd_ask(question: str) -> int:
    """One-shot capture-and-ask, without the overlay. Useful for debugging."""
    from overlay.capture import CaptureError, capture_game
    from overlay.client import SpireClient, sly_data_for

    sly_data = None
    try:
        image_b64, media_type, source = capture_game()
        sly_data = sly_data_for(image_b64, media_type)
        print(f"[captured {source}]")
    except CaptureError as error:
        print(f"[no screenshot: {error}]")

    client = SpireClient()
    if not client.is_up():
        print(f"error: no neuro-san server at {client.host}:{client.port}. Start it with `ns run`.", file=sys.stderr)
        return 1

    answer = client.ask(question, sly_data=sly_data, on_progress=lambda s: print(f"  … {s}"))
    print("\n" + answer.text + "\n")
    return 0 if answer.ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Spire Coach overlay for Slay the Spire 2.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="verify permissions, game and server")
    group.add_argument("--capture", metavar="PATH", help="capture the game to a PNG and exit")
    group.add_argument("--run-state", action="store_true", help="print the run save (deck, relics) and exit")
    group.add_argument("--ask", metavar="QUESTION", help="ask one question without the overlay")
    parser.add_argument("--hotkey", help="override the toggle hotkey, e.g. 'cmd+shift+space'")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )

    if args.check:
        return cmd_check()
    if args.capture:
        return cmd_capture(args.capture)
    if args.run_state:
        return cmd_run_state()
    if args.ask:
        return cmd_ask(args.ask)

    from overlay.app import run

    run(hotkey=args.hotkey)
    return 0


if __name__ == "__main__":
    sys.exit(main())
