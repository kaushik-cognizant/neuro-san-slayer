"""Vision tool that turns a Slay the Spire 2 screenshot into structured game state.

This is the only place in the network that ever sees the screenshot. The overlay
puts the image into ``sly_data`` so the bytes never enter any coordinating agent's
prompt; this tool pulls it out, sends it to a vision model, and hands back JSON.

What the model read is then merged with the game's own run save (see
``run_save.py``), which is authoritative for the deck, the relics, the potions,
the character and the act. The screen keeps everything that moves during a
fight. The result is one state object the rest of the network can trust.
"""

import base64
import binascii
import json
import logging
import os
from typing import Any
from typing import Dict
from typing import Union

from anthropic import APIStatusError
from anthropic import AsyncAnthropic
from neuro_san.interfaces.coded_tool import CodedTool

from .run_save import read_run_save

# Opus. Sonnet ties it on synthetic screens but intermittently zeroes an enemy's
# block or intent on real combat art, and those two numbers are the whole of the
# damage math. See tests/eval_vision_models.py.
DEFAULT_MODEL = "claude-opus-5"
MAX_TOKENS = 4096

# The game's save file owns these: they change only when the player changes
# room, which is exactly when the game rewrites the save. Reading relic names
# off icons is guesswork, and the deck is never fully on screen at all.
_SAVE_AUTHORITATIVE = ("character", "act", "act_name", "ascension", "relics", "potions")

# The screen owns these while it can actually see them -- they move during a fight
# and the save will not have caught up. But the schema reports anything it could
# not read as 0, and a stale real number beats a confident zero, so the save
# backfills whenever the reading came back empty.
_SAVE_FILLS_GAPS = ("hp", "max_hp", "gold", "max_energy")

# Everything under "combat", "choices" and "map_paths" stays screen-only: it has
# no equivalent in the save at all.

# An unreadable entry naming one of these has been answered by the save.
_SAVE_RESOLVES = ("relic", "potion", "character", "deck")

SCREEN_KINDS = [
    "combat",
    "card_reward",
    "map",
    "shop",
    "event",
    "rest",
    "chest",
    "boss_relic",
    "deck_view",
    "potion_reward",
    "game_over",
    "menu",
    "unknown",
]

# Anthropic caps a strict schema at 16 union-typed parameters, and a nullable
# field counts as a union. Rather than spend that budget, nothing here is
# nullable: unknown numbers come back as 0, unknown strings as "", and whatever
# could not actually be read is named in the top-level "unreadable" list.
_INT = {"type": "integer"}
_STR = {"type": "string"}
_STR_ARRAY = {"type": "array", "items": {"type": "string"}}


def _obj(properties: Dict[str, Any]) -> Dict[str, Any]:
    """Build a strict object schema requiring all of its properties."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


GAME_STATE_SCHEMA = _obj(
    {
        "screen": {
            "type": "string",
            "enum": SCREEN_KINDS,
            "description": "Which Slay the Spire 2 screen is currently showing.",
        },
        "run": _obj(
            {
                "character": _STR,
                "act": _INT,
                "floor": _INT,
                "hp": _INT,
                "max_hp": _INT,
                "gold": _INT,
                "relics": _STR_ARRAY,
                "potions": _STR_ARRAY,
            }
        ),
        "combat": _obj(
            {
                "in_combat": {"type": "boolean"},
                "player_block": _INT,
                "player_energy": _STR,
                "player_powers": _STR_ARRAY,
                "enemies": {
                    "type": "array",
                    "items": _obj(
                        {
                            "name": {"type": "string"},
                            "hp": _INT,
                            "max_hp": _INT,
                            "block": _INT,
                            "intent": _STR,
                            "intent_damage": _INT,
                            "intent_hits": _INT,
                            "powers": _STR_ARRAY,
                        }
                    ),
                },
                "hand": {
                    "type": "array",
                    "items": _obj(
                        {
                            "name": {"type": "string"},
                            "cost": _STR,
                            "upgraded": {"type": "boolean"},
                            "text": _STR,
                        }
                    ),
                },
                "draw_pile_count": _INT,
                "discard_pile_count": _INT,
            }
        ),
        "choices": {
            "type": "array",
            "description": "Everything the player can pick right now: offered cards, shop stock, event options, campfire options, map nodes.",
            "items": _obj(
                {
                    "label": {"type": "string"},
                    "detail": _STR,
                    "cost": _STR,
                }
            ),
        },
        "map_paths": {
            "type": "array",
            "description": "Reachable routes from the current map position, nearest node first. Empty when not on the map screen.",
            "items": _obj(
                {
                    "direction": {"type": "string"},
                    "nodes": _STR_ARRAY,
                }
            ),
        },
        "unreadable": {
            "type": "array",
            "description": "Anything genuinely present on screen but too small, blurred or occluded to read reliably.",
            "items": {"type": "string"},
        },
        "notes": {
            "type": "string",
            "description": "Anything else that matters and does not fit the fields above.",
        },
    }
)

READER_PROMPT = """You are reading a screenshot of Slay the Spire 2 (early access) and \
transcribing what is on it into structured data.

You are a TRANSCRIBER, not a coach. Report only what is actually visible.

Rules:
- Read numbers off the screen exactly. Do not round, infer, or fill in from memory of
  the first Slay the Spire — this is the sequel and its numbers differ.
- Enemy intents: report the damage number shown and how many hits it is. An intent
  reading "6x3" or "2x5" is damage FIRST, hits SECOND — "2x5" is intent_damage 2 with
  intent_hits 5, five hits of two. Never swap the two numbers: the total is the same
  but block and per-hit effects are not.
- Enemy block: an enemy holding block shows a shield badge with a number at the start
  of its health bar, and the bar itself is tinted blue instead of red. Read that number
  into `block`. A red bar with no shield badge is block 0. Do not confuse the shield
  with other status badges sitting under the bar, which are powers, not block.
- Copy card names and card text verbatim, including the numbers on them.
- Set `combat.in_combat` false and leave its other fields empty when no fight is showing.
- `choices` is whatever the player can click right now — the three cards at a reward,
  the shop's stock with prices, the event's options, the campfire's options.
- If something is on screen but you cannot read it reliably, name it in `unreadable`
  rather than guessing at it. A wrong number is worse than a missing one.
- There are no null fields. Use 0 for a number you cannot see and "" for a string
  you cannot see, and list that field in `unreadable` so nobody mistakes the
  placeholder for a real reading.

Pay particular attention to: {focus}
"""


class ReadGameScreen(CodedTool):
    """Turn the captured screenshot in sly_data into a structured game state dict."""

    logger = logging.getLogger(__name__)

    async def async_invoke(self, args: Dict[str, Any], sly_data: Dict[str, Any]) -> Union[Dict[str, Any], str]:
        """
        :param args: LLM-supplied args. Uses "focus" to steer the reader's attention.
        :param sly_data: Carries "screenshot_b64" and "screenshot_media_type" from the
                         overlay. Never surfaced to any LLM prompt.
        :return: The game state as a dict, or an error dict the caller can act on.
        """
        image_b64: str = sly_data.get("screenshot_b64")
        if not image_b64:
            return {
                "error": "no_screenshot",
                "message": "No screenshot was supplied with this request. Ask the player to press the capture hotkey again.",
            }

        media_type: str = sly_data.get("screenshot_media_type", "image/png")
        focus: str = args.get("focus") or "everything relevant to the current decision"
        model: str = os.environ.get("SPIRE_VISION_MODEL", DEFAULT_MODEL)

        # Fail fast on a corrupt payload rather than burning an API call on it.
        try:
            base64.b64decode(image_b64, validate=True)
        except (binascii.Error, ValueError):
            return {"error": "bad_screenshot", "message": "The screenshot payload was not valid base64."}

        content = [
            {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": image_b64}},
            {"type": "text", "text": READER_PROMPT.format(focus=focus)},
        ]

        client = AsyncAnthropic()
        try:
            text: str = await self._read(client, model, content)
        except APIStatusError as error:
            self.logger.error("Vision call failed: %s", error)
            return {"error": "vision_failed", "message": f"Could not read the screen: {error}"}
        finally:
            await client.close()

        try:
            state: Dict[str, Any] = json.loads(text)
        except json.JSONDecodeError:
            # Better to hand the agents the raw reading than nothing at all.
            self.logger.warning("Vision model returned non-JSON; passing through as raw text.")
            state = {"screen": "unknown", "raw_reading": text}

        state["focus"] = focus
        return self._with_run_save(state)

    def _with_run_save(self, state: Dict[str, Any]) -> Dict[str, Any]:
        """Overlay the game's own save file on top of what the model saw.

        The merge is done here, in code, rather than left to an agent: the save
        is simply more reliable than a pixel reading for the fields it covers,
        and that should not be re-litigated on every question.
        """
        save = read_run_save()
        if "error" in save:
            # Screenshot-only advice is still worth giving.
            self.logger.info("Run save unavailable, using vision only: %s", save.get("message"))
            state["run_save"] = {"used": False, "reason": save.get("message", "unavailable")}
            return state

        run: Dict[str, Any] = state.setdefault("run", {})
        for field in _SAVE_AUTHORITATIVE:
            value = save.get(field)
            if value in ("", [], None) or (field == "act" and not value):
                continue
            run[field] = value

        for field in _SAVE_FILLS_GAPS:
            if not run.get(field) and save.get(field):
                run[field] = save[field]

        run["deck"] = save.get("deck", [])
        run["deck_size"] = save.get("deck_size", 0)

        # Whatever the save just supplied is no longer missing.
        unreadable = state.get("unreadable")
        if isinstance(unreadable, list):
            state["unreadable"] = [
                entry
                for entry in unreadable
                if not any(word in str(entry).lower() for word in _SAVE_RESOLVES)
            ]

        state["run_save"] = {
            "used": True,
            "age_seconds": save.get("age_seconds"),
            "stale": save.get("stale"),
            "schema_recognised": save.get("schema_recognised"),
        }
        if save.get("note"):
            state["run_save"]["note"] = save["note"]
        return state

    async def _read(self, client: AsyncAnthropic, model: str, content: Any) -> str:
        """Call the vision model, preferring a schema-constrained response."""
        request: Dict[str, Any] = {
            "model": model,
            "max_tokens": MAX_TOKENS,
            "messages": [{"role": "user", "content": content}],
            # Transcription is perception, not reasoning. Low effort keeps the
            # overlay responsive; the advisor agents do the thinking downstream.
            "output_config": {"effort": "low"},
            "thinking": {"type": "adaptive"},
        }

        try:
            constrained = dict(request)
            constrained["output_config"] = {
                "effort": "low",
                "format": {"type": "json_schema", "schema": GAME_STATE_SCHEMA},
            }
            response = await client.messages.create(**constrained)
        except APIStatusError as error:
            if error.status_code != 400:
                raise
            # Some models/endpoints reject the schema. Fall back to asking for JSON.
            self.logger.warning("Structured output rejected (%s); retrying unconstrained.", error)
            request["system"] = "Reply with a single JSON object and nothing else. No prose, no code fences."
            response = await client.messages.create(**request)

        return "".join(block.text for block in response.content if block.type == "text").strip()
