"""Read Slay the Spire 2's own save file for the live run.

The game writes the current run to plain JSON under Steam's userdata directory
every time the player changes room. That file is authoritative for everything a
screenshot cannot show reliably -- the deck list, exact relic and potion ids,
the character and the act -- so it is read directly instead of being guessed at
from pixels.

This is a read-only consumer of a file the player already owns. Nothing is
written back, no game process is touched, and Steam Cloud is left alone.
"""

import glob
import json
import logging
import os
import time
from typing import Any
from typing import Dict
from typing import List
from typing import Optional

LOGGER = logging.getLogger(__name__)

DEFAULT_APP_ID = "2868840"
SAVE_NAME = "current_run.save"

# Bumped by Mega Crit whenever the save layout changes. A mismatch is not fatal
# -- every read below is defensive -- but it is worth telling the agents that
# the shape may have moved under us.
KNOWN_SCHEMA_VERSION = 16

# Older than this and the run has almost certainly moved on. The deck is still
# worth having; the numbers alongside it are not.
STALE_AFTER_SECONDS = 900


def _humanise(identifier: Any) -> str:
    """Turn "CARD.STRIKE_IRONCLAD" into "Strike Ironclad"."""
    text = str(identifier or "")
    if "." in text:
        text = text.split(".", 1)[1]
    return text.replace("_", " ").title()


def save_glob() -> str:
    """Where to look for the run save, honouring an explicit override."""
    override = os.environ.get("SPIRE_SAVE_PATH")
    if override:
        return os.path.expanduser(override)

    app_id = os.environ.get("SPIRE_STEAM_APP_ID", DEFAULT_APP_ID)
    return os.path.expanduser(
        f"~/Library/Application Support/Steam/userdata/*/{app_id}"
        f"/remote/profile*/saves/{SAVE_NAME}"
    )


def find_save_file() -> Optional[str]:
    """The most recently written run save across every Steam account and profile."""
    matches = [path for path in glob.glob(save_glob()) if os.path.isfile(path)]
    if not matches:
        return None
    # Several profiles can each hold a run; the freshest one is the live one.
    return max(matches, key=os.path.getmtime)


def _deck_summary(deck: List[Dict[str, Any]]) -> List[str]:
    """Fold a 27-entry deck into "3x Strike Ironclad" lines, biggest stack first."""
    counts: Dict[str, int] = {}
    for card in deck:
        if not isinstance(card, dict):
            continue
        name = _humanise(card.get("id"))
        level = card.get("current_upgrade_level") or 0
        if level:
            name += "+" if level == 1 else f"+{level}"
        counts[name] = counts.get(name, 0) + 1

    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return [f"{count}x {name}" if count > 1 else name for name, count in ordered]


def _ids(entries: Any) -> List[str]:
    """Pull readable names out of a list of {"id": ...} records."""
    if not isinstance(entries, list):
        return []
    return [_humanise(entry.get("id")) for entry in entries if isinstance(entry, dict)]


def read_run_save(path: Optional[str] = None) -> Dict[str, Any]:
    """Load and normalise the live run save.

    :param path: Explicit save file, or None to discover the newest one.
    :return: A normalised run state, or a dict with an "error" key explaining why
             not. Never raises -- a missing or malformed save must degrade to
             screenshot-only advice rather than break the answer.
    """
    path = path or find_save_file()
    if not path:
        return {
            "error": "no_save_found",
            "message": f"No {SAVE_NAME} under {save_glob()}. The run save appears once a run is started.",
        }

    try:
        with open(path, encoding="utf-8") as stream:
            raw: Dict[str, Any] = json.load(stream)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as error:
        # The game rewrites this file in place, so a read can land mid-write.
        LOGGER.warning("Could not read run save %s: %s", path, error)
        return {"error": "unreadable_save", "message": f"Could not read {path}: {error}"}

    players = raw.get("players") or []
    player: Dict[str, Any] = players[0] if players and isinstance(players[0], dict) else {}

    acts = raw.get("acts") or []
    act_index = raw.get("current_act_index")
    act_id = ""
    if isinstance(act_index, int) and 0 <= act_index < len(acts):
        entry = acts[act_index]
        act_id = _humanise(entry.get("id")) if isinstance(entry, dict) else ""

    deck = player.get("deck") or []
    schema_version = raw.get("schema_version")
    save_time = raw.get("save_time") or 0
    age = int(time.time() - save_time) if save_time else -1

    state: Dict[str, Any] = {
        "path": path,
        "age_seconds": age,
        "stale": age > STALE_AFTER_SECONDS or age < 0,
        "schema_version": schema_version,
        "schema_recognised": schema_version == KNOWN_SCHEMA_VERSION,
        "character": _humanise(player.get("character_id")),
        "act": act_index + 1 if isinstance(act_index, int) else 0,
        "act_name": act_id,
        "ascension": raw.get("ascension", 0),
        "seed": (raw.get("rng") or {}).get("seed", ""),
        "hp": player.get("current_hp", 0),
        "max_hp": player.get("max_hp", 0),
        "gold": player.get("gold", 0),
        "max_energy": player.get("max_energy", 0),
        "deck": _deck_summary(deck),
        "deck_size": len(deck),
        "relics": _ids(player.get("relics")),
        "potions": _ids(player.get("potions")),
        "run_time_seconds": raw.get("run_time", 0),
    }

    if not state["schema_recognised"]:
        state["note"] = (
            f"Save schema_version is {schema_version}, not the {KNOWN_SCHEMA_VERSION} this "
            "reader was written against. Fields may be missing or wrong; prefer the screen "
            "where the two disagree."
        )
    return state
