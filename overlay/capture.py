"""Screen capture for the Spire Coach overlay.

Targets the Slay the Spire 2 window specifically when it can be found, so the
overlay panel itself never ends up in the shot, and falls back to the main
display otherwise.
"""

import base64
import logging
import os
import subprocess
import tempfile
from typing import Dict
from typing import List
from typing import Optional
from typing import Tuple

import Quartz
from PIL import Image

LOGGER = logging.getLogger(__name__)

SCREENCAPTURE = "/usr/sbin/screencapture"
GAME_HINTS = ("slay the spire", "slaythespire")

# Steam puts game names in its own window titles -- the library page for Slay the
# Spire 2 is titled exactly that -- so a title match on one of these processes is
# the launcher, not the game, and must never win.
LAUNCHER_OWNERS = ("steam", "steam helper", "steamwebhelper", "steamwebhelper (renderer)")

# Anthropic scales any image whose long edge exceeds 1568px down to that size
# before the model sees it, so sending more pixels costs bytes and buys nothing.
DEFAULT_MAX_EDGE = 1568
MEDIA_TYPE = "image/png"


class CaptureError(RuntimeError):
    """Raised when the screen could not be captured."""


def has_screen_permission() -> bool:
    """True when this process already holds Screen Recording permission."""
    return bool(Quartz.CGPreflightScreenCaptureAccess())


def request_screen_permission() -> bool:
    """Prompt for Screen Recording permission. Only shows the dialog once per app."""
    return bool(Quartz.CGRequestScreenCaptureAccess())


def find_game_window() -> Optional[Dict[str, object]]:
    """Locate the Slay the Spire 2 window, or None if the game is not running."""
    options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    windows: List[Dict] = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []

    fallback: Optional[Dict[str, object]] = None

    for window in windows:
        owner = str(window.get("kCGWindowOwnerName") or "").lower()
        title = str(window.get("kCGWindowName") or "").lower()

        by_owner = any(hint in owner for hint in GAME_HINTS)
        by_title = any(hint in title for hint in GAME_HINTS)
        if not (by_owner or by_title):
            continue
        if owner in LAUNCHER_OWNERS and not by_owner:
            continue

        bounds = window.get("kCGWindowBounds") or {}
        # Skip the tiny helper windows Steam and Godot keep around.
        if bounds.get("Width", 0) < 400 or bounds.get("Height", 0) < 300:
            continue

        candidate = {
            "id": int(window.get("kCGWindowNumber")),
            "owner": str(window.get("kCGWindowOwnerName") or ""),
            "width": int(bounds.get("Width", 0)),
            "height": int(bounds.get("Height", 0)),
            # Top-left origin, global across displays -- used to work out which
            # monitor the game is on so the panel opens over it.
            "x": float(bounds.get("X", 0)),
            "y": float(bounds.get("Y", 0)),
            # Compared against the overlay's own level to explain a panel that
            # comes up behind the game.
            "level": int(window.get("kCGWindowLayer") or 0),
        }

        # The process name is the game itself; a title-only hit is something
        # merely talking about the game, so keep looking for a better match.
        if by_owner:
            return candidate
        if fallback is None:
            fallback = candidate

    return fallback


def _run_screencapture(args: List[str], path: str) -> bool:
    """Run screencapture and report whether it produced a non-empty file."""
    try:
        result = subprocess.run(
            [SCREENCAPTURE, *args, path], capture_output=True, timeout=15, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        LOGGER.warning("screencapture failed: %s", error)
        return False

    if result.returncode != 0:
        LOGGER.warning("screencapture exited %s: %s", result.returncode, result.stderr.decode().strip())
        return False
    return os.path.exists(path) and os.path.getsize(path) > 0


def capture_game(max_edge: Optional[int] = None) -> Tuple[str, str, str]:
    """Capture the game (or the main display) and return it ready to upload.

    :param max_edge: Long-edge pixel budget for the returned image.
    :return: (base64 PNG, media type, human-readable description of the source)
    :raises CaptureError: if nothing could be captured.
    """
    if max_edge is None:
        max_edge = int(os.environ.get("SPIRE_MAX_IMAGE_PX", DEFAULT_MAX_EDGE))

    if not has_screen_permission():
        request_screen_permission()
        raise CaptureError(
            "Screen Recording permission is not granted.\n"
            "Open System Settings > Privacy & Security > Screen & System Audio Recording, "
            "enable the app running Spire Coach (usually Terminal or iTerm), then restart it."
        )

    window = find_game_window()
    handle, path = tempfile.mkstemp(suffix=".png", prefix="spire_")
    os.close(handle)

    try:
        source: str
        captured = False

        if window is not None:
            # -x silent, -o no window shadow, -l target this window id.
            captured = _run_screencapture(["-x", "-o", "-l", str(window["id"])], path)
            source = f"{window['owner']} window ({window['width']}x{window['height']})"

        if not captured:
            # Either the game is not running, or the window-targeted grab came
            # back empty (which happens with some fullscreen compositing paths).
            captured = _run_screencapture(["-x"], path)
            source = "main display" if window is None else f"main display (window grab failed for {window['owner']})"

        if not captured:
            raise CaptureError(
                "screencapture produced no image. Check Screen Recording permission for your terminal."
            )

        return (*_encode(path, max_edge), source)
    finally:
        if os.path.exists(path):
            os.unlink(path)


def _encode(path: str, max_edge: int) -> Tuple[str, str]:
    """Downscale to the pixel budget and base64-encode as PNG."""
    with Image.open(path) as image:
        image = image.convert("RGB")
        longest = max(image.size)
        if longest > max_edge:
            scale = max_edge / longest
            new_size = (max(1, round(image.width * scale)), max(1, round(image.height * scale)))
            # LANCZOS keeps small UI text legible; the model has to read card numbers.
            image = image.resize(new_size, Image.LANCZOS)

        handle, resized = tempfile.mkstemp(suffix=".png", prefix="spire_small_")
        os.close(handle)
        try:
            image.save(resized, format="PNG", optimize=True)
            with open(resized, "rb") as stream:
                return base64.b64encode(stream.read()).decode("ascii"), MEDIA_TYPE
        finally:
            os.unlink(resized)
