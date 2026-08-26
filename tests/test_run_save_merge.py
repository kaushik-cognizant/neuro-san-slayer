"""Checks for the run-save / screenshot merge in ReadGameScreen.

Runnable on its own -- no pytest, no API calls, no game required:

    uv run python tests/test_run_save_merge.py
"""

import os
import sys

# Running this file directly puts tests/ on sys.path, not the project root.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from coded_tools.spire_coach.read_screen import ReadGameScreen
from coded_tools.spire_coach.run_save import _deck_summary
from coded_tools.spire_coach.run_save import _humanise

RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append((name, bool(condition), detail))


def main() -> int:
    check("humanise strips the namespace", _humanise("CARD.STRIKE_IRONCLAD") == "Strike Ironclad")
    check("humanise survives junk", _humanise(None) == "")

    deck = [
        {"id": "CARD.STRIKE_IRONCLAD"},
        {"id": "CARD.STRIKE_IRONCLAD"},
        {"id": "CARD.BASH", "current_upgrade_level": 1},
        {"id": "CARD.FEED", "current_upgrade_level": 2},
        "not-a-dict",
    ]
    summary = _deck_summary(deck)
    check("duplicates fold into a count", "2x Strike Ironclad" in summary, summary)
    check("one upgrade renders as +", "Bash+" in summary, summary)
    check("two upgrades render as +2", "Feed+2" in summary, summary)
    check("malformed entries are skipped", len(summary) == 3, summary)

    tool = ReadGameScreen()

    # A menu screen: the reader saw nothing, so the save must backfill.
    menu = {"screen": "menu", "run": {"hp": 0, "max_hp": 0, "gold": 0, "character": ""},
            "unreadable": ["Relic names (icons only)", "Character name", "Enemy intent"]}
    merged = tool._with_run_save(menu)
    if merged["run_save"]["used"]:
        run = merged["run"]
        check("deck is populated from the save", run.get("deck_size", 0) > 0, run.get("deck_size"))
        check("character comes from the save", run.get("character"), run.get("character"))
        check("zero hp is backfilled", run.get("hp", 0) > 0, run.get("hp"))
        check("zero gold is backfilled", run.get("gold", 0) > 0, run.get("gold"))
        check("save-answered gaps are dropped from unreadable",
              "Relic names (icons only)" not in merged["unreadable"], merged["unreadable"])
        check("genuine gaps are kept in unreadable",
              "Enemy intent" in merged["unreadable"], merged["unreadable"])

        # A live combat screen: the reader's numbers must survive the merge.
        combat = {"screen": "combat", "run": {"hp": 12, "max_hp": 110, "gold": 7}, "unreadable": []}
        live = tool._with_run_save(combat)
        check("live hp beats the save", live["run"]["hp"] == 12, live["run"]["hp"])
        check("live gold beats the save", live["run"]["gold"] == 7, live["run"]["gold"])
    else:
        print(f"  (no run save available: {merged['run_save'].get('reason')})")
        print("  skipping the merge checks that need one\n")

    # No save at all must degrade, not explode.
    os.environ["SPIRE_SAVE_PATH"] = "/nonexistent/current_run.save"
    degraded = tool._with_run_save({"screen": "combat", "run": {"hp": 30}})
    check("missing save degrades cleanly", degraded["run_save"]["used"] is False)
    check("screen data survives a missing save", degraded["run"]["hp"] == 30)
    del os.environ["SPIRE_SAVE_PATH"]

    failed = 0
    for name, ok, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   {detail}" if not ok and detail else ""))
        failed += not ok
    print(f"\n{len(RESULTS) - failed}/{len(RESULTS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
