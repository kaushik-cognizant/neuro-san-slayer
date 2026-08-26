"""Coded tool exposing Slay the Spire 2's own run save to the agent network.

Costs no API call and no screenshot: it reads the JSON the game already writes.
Use it for anything about the run's composition -- the deck above all, which is
never fully on screen and therefore invisible to the vision tool.
"""

import logging
from typing import Any
from typing import Dict
from typing import Union

from neuro_san.interfaces.coded_tool import CodedTool

from .run_save import read_run_save


class ReadRunState(CodedTool):
    """Return the live run's deck, relics, potions, character and act."""

    logger = logging.getLogger(__name__)

    async def async_invoke(self, args: Dict[str, Any], sly_data: Dict[str, Any]) -> Union[Dict[str, Any], str]:
        """
        :param args: Unused. The save location is discovered, not supplied.
        :param sly_data: Unused. Nothing here comes from the overlay.
        :return: The normalised run state, or a dict with an "error" key.
        """
        state = read_run_save()
        if "error" in state:
            self.logger.warning("Run save unavailable: %s", state.get("message"))
        return state
