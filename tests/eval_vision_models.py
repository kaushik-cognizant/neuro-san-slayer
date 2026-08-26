"""Score vision models on Slay the Spire 2 screen transcription.

Uses the production prompt and schema from read_screen.py so the numbers mean
something, and grades against two sources of truth:

  * tests/mock_screen.py  -- synthetic, every value known exactly
  * a live game capture   -- graded on what current_run.save can vouch for

    uv run python tests/eval_vision_models.py            # both models, 2 trials
    uv run python tests/eval_vision_models.py --trials 3
"""

import argparse
import asyncio
import base64
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

from coded_tools.spire_coach.read_screen import GAME_STATE_SCHEMA, READER_PROMPT  # noqa: E402

FOCUS = "everything relevant to the current decision"

# Ground truth for tests/mock_screen.py, read straight off its draw calls.
MOCK_TRUTH = {
    "run.character": "Ironclad",
    "run.hp": 42, "run.max_hp": 61, "run.gold": 143, "run.act": 1, "run.floor": 12,
    "run.relics": {"burning blood", "vajra", "anchor"},
    "run.potions": {"fire potion", "block potion"},
    "combat.player_block": 0,
    "combat.draw_pile_count": 4,
    "combat.discard_pile_count": 3,
    "enemy.Jaw Worm.hp": 34, "enemy.Jaw Worm.max_hp": 44,
    "enemy.Jaw Worm.intent_damage": 12, "enemy.Jaw Worm.intent_hits": 1,
    "enemy.Cultist.hp": 22, "enemy.Cultist.max_hp": 50, "enemy.Cultist.block": 5,
    "enemy.Cultist.intent_damage": 6, "enemy.Cultist.intent_hits": 3,
    "hand.Strike.cost": "1", "hand.Bash.cost": "2", "hand.Defend.cost": "1",
    "hand.Inflame.cost": "1", "hand.Anger.cost": "0",
}
MOCK_HAND = {"strike", "bash", "defend", "inflame", "anger"}


# Ground truth for /tmp/eval_event.png, read off the image by hand. This is the
# real game's art, and the choice text is what the coach actually has to act on.
EVENT_TRUTH_SCALARS = {
    "screen": "event",
    "run.hp": 110, "run.max_hp": 110, "run.gold": 140, "run.floor": 34,
}
EVENT_CHOICES = {
    "fiddle": "at the start of each turn, draw 2 additional cards. you may not draw cards during your turn.",
    "preserved fog": "remove 3 cards from your deck. add folly to your deck.",
    "music box": "create an ethereal copy of the first attack you play each turn.",
}


def _norm(text):
    return " ".join(str(text or "").lower().split()).strip(" .")


def score_event(state, _save=None):
    """Grade a real-art event screen on the text a player has to act on."""
    checks = []
    for key, expected in EVENT_TRUTH_SCALARS.items():
        actual = state.get("screen") if key == "screen" else _get(state, key)
        ok = str(actual).strip().lower() == str(expected).lower()
        checks.append((key, expected, actual, ok))

    offered = _get(state, "choices") or []
    labels = {_norm(c.get("label")): c for c in offered if isinstance(c, dict)}
    for name, text in EVENT_CHOICES.items():
        entry = labels.get(name) or next((v for k, v in labels.items() if name in k), None)
        checks.append((f"choice.{name}.present", True, bool(entry), bool(entry)))
        # Verbatim text is the whole point: a paraphrased card is a wrong card.
        got = _norm(entry.get("detail")) if entry else None
        checks.append((f"choice.{name}.text", _norm(text), got, got == _norm(text)))

    checks.append(("choices==3", 3, len(offered), len(offered) == 3))
    passed = sum(1 for *_, ok in checks if ok)
    return passed, len(checks), [c for c in checks if not c[3]]


# Ground truth for a real combat screen (/tmp/eval_combat.png), read off the image
# by hand. Two things are deliberately NOT graded because they are genuinely not on
# screen: enemy names (this game never labels them) and card text (the hand is
# clipped by the bottom of the window). A model is right to leave those out.
COMBAT_TRUTH_SCALARS = {
    "screen": "combat",
    "combat.in_combat": True,
    "run.hp": 110, "run.max_hp": 110, "run.gold": 140, "run.floor": 35,
    "combat.draw_pile_count": 20,
    "combat.discard_pile_count": 0,
}
COMBAT_ENERGY = {"3/3", "3"}
# Keyed by max_hp -- with no names on screen, position/HP is the only stable handle.
COMBAT_ENEMIES = {
    55: {"hp": 55, "intent_damage": 4, "intent_hits": 1},
    41: {"hp": 41, "block": 25, "intent_damage": 2, "intent_hits": 5},
}
COMBAT_HAND = {"folly", "shrug it off", "dominate", "tremble", "setup strike"}


def score_combat(state, _save=None):
    """Grade a real combat board: the numbers a turn actually turns on."""
    checks = []
    for key, expected in COMBAT_TRUTH_SCALARS.items():
        actual = state.get("screen") if key == "screen" else _get(state, key)
        checks.append((key, expected, actual, str(actual).lower() == str(expected).lower()))

    energy = str(_get(state, "combat.player_energy") or "").strip()
    checks.append(("combat.player_energy", "3/3 or 3", energy, energy in COMBAT_ENERGY))

    enemies = _get(state, "combat.enemies") or []
    # The player is on the left at 110/110; counting them as an enemy is a real error.
    checks.append(("enemy count", 2, len(enemies), len(enemies) == 2))

    for max_hp, fields in COMBAT_ENEMIES.items():
        entry = next((e for e in enemies if isinstance(e, dict)
                      and str(e.get("max_hp")) == str(max_hp)), None)
        checks.append((f"enemy[{max_hp}].found", True, bool(entry), bool(entry)))
        for field, expected in fields.items():
            actual = entry.get(field) if entry else None
            checks.append((f"enemy[{max_hp}].{field}", expected, actual,
                           str(actual) == str(expected)))

    hand = _get(state, "combat.hand") or []
    got = {_norm(c.get("name")).rstrip("+") for c in hand if isinstance(c, dict)}
    checks.append(("hand size", 5, len(hand), len(hand) == 5))
    for name in COMBAT_HAND:
        checks.append((f"hand.{name}", True, name in got, name in got))

    passed = sum(1 for *_, ok in checks if ok)
    return passed, len(checks), [c for c in checks if not c[3]]


def _get(state, dotted):
    node = state
    for part in dotted.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _named(entries, name):
    for entry in entries or []:
        if isinstance(entry, dict) and name.lower() in str(entry.get("name", "")).lower():
            return entry
    return None


def score_mock(state):
    """Return (passed, total, failures) for a reading of the mock screen."""
    checks = []
    for key, expected in MOCK_TRUTH.items():
        if key.startswith("enemy."):
            _, name, field = key.split(".", 2)
            entry = _named(_get(state, "combat.enemies"), name)
            actual = entry.get(field) if entry else None
        elif key.startswith("hand."):
            _, name, field = key.split(".", 2)
            entry = _named(_get(state, "combat.hand"), name)
            actual = entry.get(field) if entry else None
        else:
            actual = _get(state, key)

        if isinstance(expected, set):
            got = {str(v).strip().lower() for v in (actual or [])}
            ok = bool(expected & got) and len(expected & got) == len(expected)
        elif isinstance(expected, str):
            ok = str(actual or "").strip().lower() == expected.lower()
        else:
            ok = str(actual).strip() == str(expected)
        checks.append((key, expected, actual, ok))

    got_hand = {str(c.get("name", "")).strip().lower() for c in (_get(state, "combat.hand") or [])}
    checks.append(("hand.names", MOCK_HAND, got_hand, MOCK_HAND <= got_hand))
    checks.append(("screen==combat", "combat", state.get("screen"), state.get("screen") == "combat"))

    passed = sum(1 for *_, ok in checks if ok)
    return passed, len(checks), [c for c in checks if not c[3]]


def score_against_save(state, save):
    """Grade a live capture on the fields the save file can vouch for."""
    checks = []
    got_char = str(_get(state, "run.character") or "").strip().lower()
    checks.append(("run.character", save["character"], got_char or None,
                   got_char == save["character"].lower()))
    checks.append(("run.act", save["act"], _get(state, "run.act"),
                   str(_get(state, "run.act")) == str(save["act"])))

    truth = {r.lower() for r in save["relics"]}
    got = {str(r).strip().lower() for r in (_get(state, "run.relics") or [])}
    hit = len(truth & got)
    checks.append((f"run.relics ({hit}/{len(truth)} exact)", sorted(truth), sorted(got), hit == len(truth)))

    passed = sum(1 for *_, ok in checks if ok)
    return passed, len(checks), [c for c in checks if not c[3]]


async def call_anthropic(model, image_b64, media_type):
    from anthropic import AsyncAnthropic

    client = AsyncAnthropic()
    try:
        response = await client.messages.create(
            model=model, max_tokens=4096,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": image_b64}},
                {"type": "text", "text": READER_PROMPT.format(focus=FOCUS)},
            ]}],
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": GAME_STATE_SCHEMA}},
            thinking={"type": "adaptive"},
        )
        return json.loads("".join(b.text for b in response.content if b.type == "text").strip())
    finally:
        await client.close()


async def call_openai(model, image_b64, media_type):
    from openai import AsyncOpenAI

    client = AsyncOpenAI()
    try:
        response = await client.responses.create(
            model=model,
            input=[{"role": "user", "content": [
                {"type": "input_image", "image_url": f"data:{media_type};base64,{image_b64}"},
                {"type": "input_text", "text": READER_PROMPT.format(focus=FOCUS)},
            ]}],
            text={"format": {"type": "json_schema", "name": "game_state",
                             "schema": GAME_STATE_SCHEMA, "strict": True}},
            reasoning={"effort": "low"},
        )
        return json.loads(response.output_text)
    finally:
        await client.close()


async def trial(provider, model, image_b64, media_type):
    started = time.time()
    caller = call_anthropic if provider == "anthropic" else call_openai
    try:
        state = await caller(model, image_b64, media_type)
        return state, time.time() - started, None
    except Exception as error:  # a provider failure is a result, not a crash
        return None, time.time() - started, f"{type(error).__name__}: {error}"


def encode(path):
    with open(path, "rb") as handle:
        return base64.b64encode(handle.read()).decode("ascii")


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=2)
    parser.add_argument("--models",
                        default="anthropic:claude-opus-5,anthropic:claude-sonnet-5,"
                                "openai:gpt-5.5,openai:gpt-5.4-mini",
                        help="comma-separated provider:model pairs")
    parser.add_argument("--grader", default="save", choices=["save", "event", "combat"],
                        help="how to grade the live capture")
    parser.add_argument("--fixture", help="grade this image instead of capturing")
    args = parser.parse_args()

    from tests.mock_screen import build
    mock_path = "/tmp/eval_mock.png"
    build(mock_path)

    images = [("mock screen", encode(mock_path), "image/png", "mock")]
    if args.fixture:
        images.append((f"fixture {os.path.basename(args.fixture)}",
                       encode(args.fixture), "image/png", args.grader))

    from coded_tools.spire_coach.run_save import read_run_save
    from overlay.capture import capture_game, find_game_window
    save = read_run_save()
    if not args.fixture and find_game_window() and "error" not in save:
        b64, media, source = capture_game()
        images.append((f"live capture ({source})", b64, media, args.grader))
        print(f"grading live capture against save: {save['character']} act {save['act']}, "
              f"{len(save['relics'])} relics\n")
    else:
        print("no live game or no save; mock screen only\n")

    contenders = [tuple(pair.split(":", 1)) for pair in args.models.split(",") if pair.strip()]
    table = {}

    for label, b64, media, grader in images:
        print(f"=== {label} ===")
        for provider, model in contenders:
            scores, times, errors = [], [], []
            for _ in range(args.trials):
                state, elapsed, error = await trial(provider, model, b64, media)
                times.append(elapsed)
                if error:
                    errors.append(error)
                    continue
                grade = {"mock": score_mock, "event": score_event,
                         "combat": score_combat}.get(grader)
                passed, total, failures = (grade(state) if grade
                                           else score_against_save(state, save))
                scores.append(passed / total)
                table.setdefault((label, model), []).append((passed, total, failures))
            mean = statistics.mean(scores) if scores else 0.0
            print(f"  {model:16} {mean:6.1%}  ({statistics.mean(times):5.1f}s avg)"
                  + (f"  ERRORS: {errors[0][:90]}" if errors else ""))
        print()

    print("=== misses ===")
    for (label, model), runs in table.items():
        worst = max(runs, key=lambda r: len(r[2]))
        if worst[2]:
            print(f"\n{model} on {label} ({worst[0]}/{worst[1]}):")
            for key, expected, actual, _ in worst[2][:10]:
                print(f"    {key}: expected {expected!r}, got {actual!r}")


if __name__ == "__main__":
    asyncio.run(main())
