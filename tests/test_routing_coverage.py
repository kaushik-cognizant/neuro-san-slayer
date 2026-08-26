"""Checks SpireCoach can route every screen the vision tool can produce.

The `potion_reward` screen was missing from the routing table for a while and fell
through to "answer directly", bypassing DeckArchitect, which owns potion decisions.
Nothing failed loudly. This is the guard against that happening again.

    uv run python tests/test_routing_coverage.py
"""

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from coded_tools.spire_coach.describe_specialists import DescribeSpecialists  # noqa: E402
from coded_tools.spire_coach.read_screen import SCREEN_KINDS  # noqa: E402

NETWORK = "registries/spire_coach.hocon"
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))


def main() -> int:
    from pyhocon import ConfigFactory

    config = ConfigFactory.parse_file(NETWORK)
    agents = {entry.get("name", "") for entry in config.get("tools", [])}

    front = next(e for e in config.get("tools", []) if e.get("name", "") == "SpireCoach")
    instructions = str(front.get("instructions", ""))
    wired = set(front.get("tools", []))

    # 1. Every screen the reader can emit must be named in the instructions.
    for screen in SCREEN_KINDS:
        check(f"routing mentions {screen!r}", f'"{screen}"' in instructions)

    # 2. Every agent the instructions route to must exist and be wired to the front man.
    for name in ("CombatAdvisor", "DeckArchitect", "MapRouter", "SpireLore", "DescribeSpecialists"):
        check(f"{name} exists", name in agents)
        check(f"{name} wired to SpireCoach", name in wired)

    # 3. Discovery must actually return the roster, not an error.
    roster = asyncio.run(DescribeSpecialists().async_invoke({"reason": "coverage test"}, {}))
    check("DescribeSpecialists returns a roster", "error" not in roster, roster.get("message", ""))
    listed = {s["name"] for s in roster.get("specialists", [])}
    check("roster covers the specialists",
          {"CombatAdvisor", "DeckArchitect", "MapRouter", "SpireLore"} <= listed, sorted(listed))
    check("roster excludes the front man", "SpireCoach" not in listed)
    check("roster distinguishes coded tools from agents",
          {s["kind"] for s in roster.get("specialists", [])} == {"agent", "coded tool"})

    failed = 0
    for name, ok, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   {detail}" if not ok and detail else ""))
        failed += not ok
    print(f"\n{len(RESULTS) - failed}/{len(RESULTS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
