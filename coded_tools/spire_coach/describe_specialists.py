"""Lets SpireCoach ask what the other agents in its network actually do.

The routing table in SpireCoach's instructions covers the screens the vision tool
can report. This is the escape hatch for everything else: a question that does not
obviously belong to anyone, or a specialist whose remit SpireCoach is unsure of.

The roster is read from the network's own HOCON at call time rather than restated
in a prompt, so adding or re-scoping an agent shows up here immediately instead of
drifting out of sync with the instructions.
"""

import logging
import os
from typing import Any
from typing import Dict
from typing import List
from typing import Union

from neuro_san.interfaces.coded_tool import CodedTool

DEFAULT_HOCON = "registries/spire_coach.hocon"
FRONT_MAN = "SpireCoach"

# (path, mtime) -> roster. Re-parsed only when the file actually changes.
_CACHE: Dict[Any, List[Dict[str, str]]] = {}


class DescribeSpecialists(CodedTool):
    """Return the network's agents and what each one handles."""

    logger = logging.getLogger(__name__)

    async def async_invoke(self, args: Dict[str, Any], sly_data: Dict[str, Any]) -> Union[Dict[str, Any], str]:
        """
        :param args: Unused beyond "reason", which is for logging.
        :param sly_data: Unused.
        :return: {"specialists": [...]} or a dict with an "error" key.
        """
        path = os.environ.get("SPIRE_NETWORK_HOCON", DEFAULT_HOCON)
        if not os.path.isfile(path):
            return {
                "error": "network_not_found",
                "message": f"Could not find the agent network at {path!r}.",
            }

        key = (path, os.path.getmtime(path))
        if key not in _CACHE:
            try:
                _CACHE.clear()  # only ever one network; do not accumulate stale entries
                _CACHE[key] = self._parse(path)
            except Exception as error:  # a discovery aid must not break the answer
                self.logger.warning("Could not read the network roster: %s", error)
                return {"error": "unreadable_network", "message": f"Could not read {path}: {error}"}

        roster = _CACHE[key]
        self.logger.info("DescribeSpecialists -> %d entries (%s)", len(roster), args.get("reason", ""))
        return {"source": path, "specialists": roster}

    def _parse(self, path: str) -> List[Dict[str, str]]:
        """Pull name/kind/description out of every agent except the front man."""
        from pyhocon import ConfigFactory

        config = ConfigFactory.parse_file(path)
        roster: List[Dict[str, str]] = []

        for entry in config.get("tools", []):
            # pyhocon's get() raises on a missing key instead of returning None,
            # so every lookup here has to carry a default.
            name = entry.get("name", "")
            if not name or name == FRONT_MAN:
                continue

            function = entry.get("function", {}) or {}
            description = " ".join(str(function.get("description", "") or "").split())
            roster.append({
                "name": name,
                # A "class" means it runs Python and returns data; anything else reasons.
                "kind": "coded tool" if entry.get("class", None) else "agent",
                "handles": description,
            })
        return roster
