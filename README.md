# Spire Coach

An agentic **Slay the Spire 2** assistant built on [neuro-san](https://github.com/cognizant-ai-lab/neuro-san-studio).

Press a hotkey over the game and a panel floats on top of it, Steam-overlay style. Each
question grabs the screen afresh, a vision agent transcribes the board into structured
state, the game's own save file fills in the deck, and a small network of specialist
agents argues out the right play. Ask "what should I play this turn?"
and you get the line, in order, with the damage math.

```
return ──► capture screen ──► ┌─────────── neuro-san ───────────┐
                              │  SpireCoach   (routes, compiles) │
                              │    ├─ ReadGameScreen  (vision)   │
                              │    ├─ ReadRunState  (save file)  │
                              │    ├─ DescribeSpecialists        │
                              │    ├─ CombatAdvisor              │
                              │    ├─ DeckArchitect              │
                              │    ├─ MapRouter                  │
                              │    └─ SpireLore ─ WebSearch      │
                              └──────────────────────────────────┘
```

---

## Requirements

- macOS (built and tested on macOS 26.5, Apple Silicon)
- Slay the Spire 2 — the native macOS Steam build
- Python 3.13+ and [`uv`](https://docs.astral.sh/uv/)
- An `ANTHROPIC_API_KEY` (an `OPENAI_API_KEY` is optional, and only used by
  `tests/eval_vision_models.py` when comparing against GPT models)

## Setup

```bash
uv sync
```

Set your key (or put it in `.env`):

```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

**Grant Screen Recording permission** to whatever terminal you run this from —
System Settings → Privacy & Security → Screen & System Audio Recording. macOS requires
a full restart of the terminal app afterwards, not just a new tab.

Then check everything is wired up:

```bash
uv run python run_overlay.py --check
```

```
Spire Coach — preflight
----------------------------------------------
  screen recording   granted
  slay the spire 2   running (1920x1080)
  hotkey ⇧⌘Space      available (cmd+shift+space)
  run save           Ironclad act 3, 27 cards, 11 relics (94s old)
  neuro-san server   up (localhost:8080, agent 'spire_coach')
----------------------------------------------
  ready
```

## Running it

Two processes. In one terminal, the agent server:

```bash
uv run ns run
```

In another, the overlay:

```bash
uv run python run_overlay.py
```

Now play. Press **⇧⌘Space** over the game.

| Key | |
|---|---|
| `⇧⌘Space` | show / hide the overlay |
| `return` | ask |
| `⌘R` | check what the coach can see right now (captures are automatic) |
| `⌘K` | clear the transcript and start a fresh conversation |
| `esc` | hide, and give the keyboard back to the game |

The panel keeps the whole exchange on screen, oldest at the top, with each question
above its answer. A new answer scrolls its own first line to the top of the view rather
than jumping to the bottom, because the agents are told to lead with the verdict.
Follow-ups keep their context, so "why not the other one?" works — and now you can still
see what "the other one" was. `⌘K` drops the transcript and resets the server-side
context together, so a new run does not inherit the last one's conversation.

The built-in default is `⌥Space`, but the shipped `.env` sets
`SPIRE_HOTKEY=cmd+shift+space`, so `⇧⌘Space` is what actually binds. Change it there or
with `--hotkey`. Whatever is live is printed at startup, shown in `--check`, and spelled
out in the panel footer, so the three can never disagree.

On more than one display the panel opens centred on whichever screen the game is on,
re-checked every time it comes up, so a game on an external monitor gets the panel
over the game rather than on the laptop screen.

## How it works

**Every question captures fresh.** The screen is grabbed when you press `return`, not
when the panel opens, so you can leave the overlay up all fight and each question sees
the current board. The save file is re-read on every question too. Opening the panel
costs nothing — it only reports which window the next capture will target.

**The screenshot never enters an LLM prompt as an image except once.** The overlay
captures the game window by ID — which also means anything layered above the game,
including the panel itself, is absent from the shot, so it can stay on screen while it
captures. (The whole-display fallback, used only when the game window cannot be found,
has no such protection, so the panel is pulled off screen for it.) The capture is
downscaled to 1568px on the long edge — the point beyond which Anthropic
downscales anyway — and puts it in neuro-san's `sly_data` side-channel. Only
`ReadGameScreen` opens it. Everything downstream reasons over compact JSON:

```json
{
  "screen": "combat",
  "run": { "character": "Ironclad", "hp": 42, "max_hp": 61, "gold": 143,
           "relics": ["Burning Blood", "Vajra"], "potions": ["Fire Potion"],
           "deck_size": 27, "deck": ["3x Strike", "3x Defend", "Bash", "Inflame+"] },
  "combat": {
    "enemies": [ { "name": "Cultist", "hp": 22, "block": 5,
                   "intent_damage": 6, "intent_hits": 3 } ],
    "hand": [ { "name": "Bash", "cost": 2, "text": "Deal 8 damage. Apply 2 Vulnerable." } ]
  },
  "unreadable": []
}
```

`SpireCoach` reads the `screen` field and routes: combat to `CombatAdvisor`, anything
that changes the deck or spends resources to `DeckArchitect`, the map to `MapRouter`.
The table covers every value `SCREEN_KINDS` can produce, and
`tests/test_routing_coverage.py` fails if a new screen kind is added without a route —
`potion_reward` silently bypassed `DeckArchitect` for a while before that guard existed.
When a question does not fit the table, `SpireCoach` calls `DescribeSpecialists`, which
reads the roster out of this network's own HOCON, so routing degrades to a lookup rather
than a guess. `SpireLore` handles rules and tier questions and has web search, because
Slay the Spire 2 is in early access and is patched faster than any model's training data.

**No numbers are trusted from memory.** The vision agent transcribes card text verbatim
off the screen, and anything it can't read reliably goes in `unreadable` rather than
being guessed at.

**The deck comes from the game, not from pixels.** Slay the Spire 2 writes the live run
to plain JSON under Steam's userdata directory — `remote/profile*/saves/current_run.save`
— and `run_save.py` reads it. That file is authoritative for the things a screenshot
cannot show: the full deck with upgrades, exact relic and potion names, the character and
the act. Relic *icons* are not readable off a screenshot in any reliable way; the vision
model used to return things like `"Red horn"` and `"Egg/seeds"` in the `relics` array,
which read as data but were guesses.

The merge happens in code, in `ReadGameScreen._with_run_save`, so it is not re-decided on
every question:

| Field | Wins |
|---|---|
| `deck`, `relics`, `potions`, `character`, `act`, `ascension` | save — it only changes at room transitions, which is when the save is written |
| `hp`, `max_hp`, `gold`, `max_energy` | screen while it can see them; the save backfills when a reading comes back `0` |
| everything under `combat`, `choices`, `map_paths` | screen only — no equivalent exists in the save |

Nothing is written back and no game process is touched. It is a read-only consumer of a
file you already own. A missing or unparseable save is not fatal: `run_save.used` goes
`false` and the network falls back to screenshot-only advice.

Questions purely about run composition ("what's in my deck?") skip the screenshot and the
vision call entirely and go straight to `ReadRunState`.

## Layout

```
config/llm_config.hocon           one model for the whole project
registries/spire_coach.hocon      the agent network
coded_tools/spire_coach/
  read_screen.py                  vision tool: screenshot -> game state JSON
  read_run_state.py               the deck, from the game's own save file
  run_save.py                     locates and normalises current_run.save
  web_search.py                   live web search for SpireLore
  describe_specialists.py         the live agent roster, for routing fallback
overlay/
  app.py                          the floating NSPanel
  capture.py                      window-targeted screen capture
  hotkey.py                       Carbon global hotkey
  client.py                       neuro-san streaming client
tests/
  mock_screen.py                  synthetic combat screen, no game needed
  test_run_save_merge.py          screen/save merge rules
  test_routing_coverage.py        every screen kind has a route
  eval_vision_models.py           score vision models against known ground truth
slides/spire_coach.tex            two-slide overview
run_overlay.py                    entry point
LICENSE, NOTICE                   Apache-2.0 and attribution
```

## Development

Test the whole pipeline without launching the game — `tests/mock_screen.py` renders a
synthetic combat screen:

```bash
uv run python tests/mock_screen.py /tmp/mock.png
```

Other useful modes:

```bash
uv run python run_overlay.py --capture /tmp/shot.png   # see exactly what the model sees
uv run python run_overlay.py --run-state               # the deck, as the agents get it
uv run python run_overlay.py --ask "which card?"       # one-shot, no overlay
uv run python tests/test_run_save_merge.py             # merge logic, no API calls
uv run python tests/test_routing_coverage.py          # every screen has a route
uv run python tests/eval_vision_models.py --trials 3   # score vision models on real screens
uv run ns validate registries/spire_coach.hocon --verbose
```

The nsflow UI at <http://localhost:4173/> shows the network graph and lets you talk to
`spire_coach` directly, which is the fastest way to iterate on agent instructions.

## Tuning

| Where | What |
|---|---|
| `config/llm_config.hocon` | the model, for every agent |
| `registries/spire_coach.hocon` | `effort` per agent — `low` for routing and transcription, `high` for the advisors that do the math |
| `.env` → `SPIRE_VISION_MODEL` | model used by the vision tool. `tests/eval_vision_models.py` scores candidates; on a **real combat board** Opus 5 was clean in 24/24 trials, Sonnet 5 dropped an enemy block or intent to 0 in 2 of 24, and GPT-5.4-mini missed block and floor. Synthetic screens do not separate them — grade on real art. |
| `.env` → `SPIRE_MAX_IMAGE_PX` | screenshot long edge; lower is cheaper and blurrier |
| `.env` → `SPIRE_SEARCH_MODEL` | model behind `SpireLore`'s web search (default `claude-sonnet-5` — synthesising search results is not the damage math) |
| `.env` → `SPIRE_SEARCH_MAX_USES` | searches allowed per lookup (default 3) |
| `.env` → `SPIRE_HOTKEY` | the global toggle, e.g. `cmd+shift+space` |
| `.env` → `SPIRE_SAVE_PATH` | override where `current_run.save` is found; `SPIRE_STEAM_APP_ID` overrides the app id |

Measured on a real combat board: **50.6s, 19,396 tokens, 4 requests, about $0.15** — the
coordinator, the vision read, the advisor, and the compile. The vision call is a direct
SDK call from the coded tool, so it is billed on top of that token count rather than
inside it. Most of the wall clock is the advisors thinking at `high` effort; drop them to
`medium` if you want it snappier. Questions that skip the screenshot — "what's in my
deck?" — come back in a fraction of that.

## Known limits

- **macOS only.** The overlay is Cocoa and the hotkey is Carbon.
- **Exclusive fullscreen.** The panel sits at `CGShieldingWindowLevel()`, so it floats
  above Godot's borderless fullscreen and above a game that has taken the display
  outright. `--check` compares the two levels and says so if the game outranks it.
- **The coach only knows what it can see, plus what the save file says.** Draw pile
  order, enemy internals and anything mid-combat that never hits the save remain
  invisible, and it will tell you when a read was unreliable.
- **The save lags by a room.** `current_run.save` is rewritten at room transitions, so
  the deck is right but a card picked seconds ago may not be in it yet. `run_save.stale`
  flags it, and HP/gold prefer the screen whenever the screen can see them.
- **Save format is not a stable API.** It is early access; `schema_version` was 16 when
  this was written. A bump does not crash anything — the reader degrades to
  screenshot-only and says so — but fields may need remapping.

## License

Apache License 2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE).

The HOCON templates this project was scaffolded with — `mcp/mcp_info.hocon` and
`registries/aaosa*.hocon`, `expertise_scoping_instructions.hocon`, `music_nerd.hocon`
— come from [neuro-san-studio](https://github.com/cognizant-ai-lab/neuro-san-studio),
Copyright Cognizant Technology Solutions Corp, and are Apache-2.0 too. They keep their
original headers.

Slay the Spire 2 is a trademark of Mega Crit Games, LLC. This is an unofficial fan tool,
not affiliated with or endorsed by Mega Crit. It ships no game assets — it reads your own
installed copy's save file locally and redistributes no game content.
