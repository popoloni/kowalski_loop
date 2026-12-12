# SPARK RUN — M1 cumulative stage

This is the complete working specification for M1 only. The current addition is Foundation. Preserve the previously accepted product; extend it rather than restarting it. The acceptance criteria below are unchanged from the canonical contract.

Implement the requirements of the current stage and keep earlier criteria passing. Future gameplay is outside this stage. Do not search for another specification or read outside the workspace. Section numbers are retained for traceability; references to a section absent here identify deferred behaviour, not a request to implement it.

Interface names and state fields are declared before all gameplay exists. Keep their types and reset values coherent. Deferred effects must not be fabricated as working features or accepted results. Real game state, DOM and clocks must satisfy this stage; do not detect tests or manufacture verifier output.

Foundation scope: deliver the local page, complete public interface and state shape, exact map and starting positions, reset/options, deep-copy state, deterministic tick counter, ready timing, real-time title/start flow, required DOM and HUD updates. Movement, collection, drone AI, collisions, overload, bonus progression and sound synthesis are not implementation work in this stage. Render the actual initial maze, collectibles, Spark and four drones on the canvas from real simulation state, using the canonical visual identity below. A blank canvas or a separate fabricated scene is not a completed foundation. Static initial-scene rendering does not require movement or drone AI. The DOM contract declares controls and attributes now; interaction effects outside the title/start flow are introduced by later criteria. Public debug methods must be callable; only the active method rows below require their gameplay effects in this stage.

## 3. Architecture constraints

- **A1.** Plain HTML, CSS and JavaScript (ES2020). No frameworks, libraries, build step, package manager, web fonts or other external resources.
- **A2.** Files: `index.html`, `css/style.css`, and one or more files in `js/`. `index.html` loads scripts with classic `<script src="js/…" defer>` tags (no `type="module"`), so the game runs when `index.html` is opened directly from disk (`file://`).
- **A3.** No network requests of any kind. No `http://` or `https://` URLs anywhere in `index.html`, `css/` or `js/` (the SVG namespace string `http://www.w3.org/2000/svg` is the only exception).
- **A4.** Simulation and rendering are separate. The simulation advances in fixed ticks (60 per second of game time) and never reads wall-clock time; rendering reads simulation state. Real-time play uses `requestAnimationFrame` with an accumulator that runs as many ticks as elapsed time requires (at most 10 per frame).
- **A5.** All randomness used by gameplay comes from a seeded pseudo-random generator (for example mulberry32). `Math.random` must not influence gameplay. The same seed and the same inputs produce the same game.
- **A6.** One global object `window.SparkRun` exposes the test hook (section 6). No other globals are required; others are allowed.
- **A7.** The page always starts in phase `title`. **Test mode:** when the page URL contains `test=1`, the simulation never advances on its own; only `SparkRun.step()` advances it. Rendering may continue. Outside test mode the game runs in real time.

## 4. Visual identity (original)

- Background: dark circuit board (`#06120c`). Walls are drawn as glowing green circuit traces (`#22c55e`) outlining wall areas, not as filled blocks. The gate is a dashed amber line (`#f59e0b`).
- Bits: small squares (`#86efac`). Cores: pulsing diamonds (`#f0abfc`).
- Spark: a rounded square body (`#7dd3fc`) with a short antenna and two eyes that look in the direction of travel; a faint glow.
- Drones: hexagonal bodies with one round lens that points in their direction of travel. Colours: hunter `#facc15` (gold), scout `#34d399` (mint), pincer `#a78bfa` (violet), drifter `#cbd5e1` (silver).
- Frightened drones: body `#334155` with white static lines; while flashing (7.8) they alternate between that and white every 15 ticks.
- Returning drones: only the lens is drawn.
- Colours are defined as CSS custom properties on `:root`; `body` has an explicit background colour.

## 5. World model

### 5.1 Maze

The maze is 27 columns × 29 rows. It is reproduced exactly below (row 0 first). Legend: `#` wall, `.` bit, `o` core, space = empty corridor, `-` gate, `=` dock interior.

```
###########################
#............#............#
#o###.######.#.######.###o#
#.###.######.#.######.###.#
#.........................#
#.###.###.#######.###.###.#
#.###.###.#######.###.###.#
#.....###.........###.....#
#####.#######.#######.#####
#####.#######.#######.#####
#####.###         ###.#####
#####.### ###-### ###.#####
#####.### #=====# ###.#####
          #=====#          
#####.### #=====# ###.#####
#####.### ####### ###.#####
#####.###         ###.#####
#####.#######.#######.#####
#####.#######.#######.#####
#.........................#
#.###.###.#######.###.###.#
#.###.###.#######.###.###.#
#o....###.... ....###....o#
###.#.###.#######.###.#.###
###.#.###.#######.###.#.###
#.....###.........###.....#
#.###.###.#######.###.###.#
#.........................#
###########################
```

Every row is exactly 27 characters (row 13 starts and ends with spaces). The maze holds 229 bits and 4 cores (233 collectibles). It is identical at the start of every level.

### 5.2 Coordinates

- A tile is addressed as `(col, row)`; `col` 0–26 left to right, `row` 0–28 top to bottom.
- Entity positions `x, y` are in tile units and refer to the entity's centre. An entity centred on tile `(c, r)` has `x = c, y = r`.
- An entity's tile is `tileX = round(x)` wrapped into 0–26, `tileY = round(y)` (JavaScript `Math.round`).
- Direction vectors: `up (0,-1)`, `down (0,1)`, `left (-1,0)`, `right (1,0)`.

### 5.7 Starting positions

| Entity | Tile | dir | state |
|---|---|---|---|
| Spark | (13, 22) | left | — |
| hunter | (13, 10) | left | `active` |
| scout | (13, 13) | up | `docked` |
| pincer | (11, 13) | up | `docked` |
| drifter | (15, 13) | up | `docked` |

The **gate exit tile** is (13, 10). The **dock centre** is (13, 13). The **bonus tile** is (13, 16).

## 6. Test hook contract

`window.SparkRun` must exist as soon as the page's scripts have run (after `DOMContentLoaded`).

| Member | Behaviour |
|---|---|
| `reset(options?)` | Starts a new game immediately and returns `getState()`. Options (all optional): `seed` (default 1), `level` (1), `lives` (3), `score` (0), `phase` (`'ready'`; may also be `'playing'` or `'title'`). Restores the full maze and the starting positions, and clears overload, bonus, events and all debug flags. `bitsEaten` = 0 and `extraLifeAwarded` = false (or true when `score` ≥ 10000). The mode schedule starts from its beginning. |
| `step(n = 1)` | Synchronously advances the simulation by `n` ticks and returns `getState()`. |
| `key(code)` | Same effect as a keydown with `KeyboardEvent.code` = `code` (for example `'Enter'`, `'Space'`, `'KeyP'`, `'Escape'`, `'KeyM'`, `'ArrowUp'`, `'KeyW'`). |
| `getState()` | Returns a deep copy, as plain JSON-compatible data, of the state described below. Mutating it has no effect on the game. |
| `debug.setScore(n)` | Sets the score. Does not award an extra life by itself. |
| `debug.setFlags(flags)` | Updates only the flags given (others keep their values). `invulnerable`: active drones cannot kill Spark. `freezeDrones`: drones do not move or change state, but targets are still computed. Flags persist until `reset`. |

Also expose these callable interface signatures now; their gameplay effects are deferred until their rules and criteria are introduced: `input(dir)`, `debug.setPlayer(tileX, tileY, dir)`, `debug.setDrone(name, props)`, `debug.setMode(mode)`, `debug.eatBits(n)`, `debug.kill()`.

State returned by `getState()` (all fields required):

```js
{
  phase: 'title'|'ready'|'playing'|'paused'|'dying'|'levelComplete'|'gameOver',
  tick: 0,               // ticks simulated since the last reset (every phase, including paused)
  level: 1, score: 0, highScore: 0, lives: 3, extraLifeAwarded: false,
  bitsEaten: 0,          // collectibles eaten this level (bits and cores)
  bitsRemaining: 233,    // collectibles left in maze.tiles
  maze: { width: 27, height: 29, tiles: [/* 29 strings; eaten collectibles become ' ' */] },
  player: { x, y, tileX, tileY, dir, nextDir, moving, speed },
  drones: [ // always 4, in the order hunter, scout, pincer, drifter
    { name, x, y, tileX, tileY, dir, state, target, speed }
  ],
  mode: 'scatter'|'chase',
  modeTicksLeft: 360,    // ticks until the next mode switch; -1 when the current mode lasts forever
  overload: { active: false, ticksLeft: 0, flashing: false, chainIndex: 0 },
  bonus: null,           // or { name, value, tileX, tileY, ticksLeft }
  audio: { available: true, muted: false, lastSfx: null },
  reducedMotion: false,
  events: []             // the last 50 events, oldest first: { tick, type, ...details }
}
```

- `dir` values are `'up'`, `'down'`, `'left'`, `'right'`; `nextDir` may also be `null`.
- `speed` is the speed in tiles per second that applies to the entity on this tick (0 when it is not moving).
- `drone.state` is `'docked'`, `'leaving'`, `'active'`, `'frightened'`, `'returning'` or `'entering'`.
- `drone.target` is `{ x, y }` with integer tile coordinates for `active` drones (the mode target, 7.4) and `returning` drones (the gate exit tile); otherwise `null`.
- Event `type` values: `bit`, `core`, `droneEaten`, `death`, `bonusSpawn`, `bonusEaten`, `bonusExpired`, `extraLife`, `levelComplete`, `modeChange`, `phase`. `phase` events carry `{ phase }`.

## 7. Game rules

### 7.1 Phases

| Phase | Behaviour | Ends |
|---|---|---|
| `title` | Title overlay. Nothing moves. | `Enter` or `Space` starts a new game (score 0, lives 3, level 1) → `ready` |
| `ready` | Entities at starting positions. Nothing moves. Lasts 120 ticks. | → `playing` |
| `playing` | Normal play. | collision, level cleared, or pause |

Other phase names remain valid state-schema values; transitions not described here are deferred.

## 9. Presentation

### 9.1 Page and DOM contract

`index.html` contains at least the following elements:

| Selector | Requirement |
|---|---|
| `#game` | The `<canvas>` the maze is drawn on. Has `role="img"` and an `aria-label`. |
| `#score` | `textContent` is the current score as a plain decimal integer (for example `1230`). |
| `#high-score` | `textContent` is `highScore` in the same format. |
| `#level` | `textContent` contains the current level number. |
| `#lives` | Attribute `data-lives` equals `lives`; shows one icon per life. |
| `#overlay` | Visible message layer. Not hidden in `title` (text contains `SPARK RUN` and `ENTER`), `ready` (`READY`), `paused` (`PAUSED`) and `gameOver` (`GAME OVER`). Hidden (`hidden` attribute or `display: none`) in `playing`. |
| `#announcer` | `aria-live="polite"`. On each phase change its text announces the phase in words: `Ready`, `Paused`, `Game over`, `Level N` (when a new level starts), `Title`. |
| `#dpad` | Four `<button>` elements with `data-dir` = `up`, `down`, `left`, `right`, each with an `aria-label`. Visible when the primary pointer is coarse (`@media (pointer: coarse)`), hidden otherwise. |
| `#mute` | `<button>`; `aria-pressed` = `"true"` when muted. Click toggles mute. |
| `#pause` | `<button>`; `aria-pressed` = `"true"` when paused. Click toggles pause during `playing`/`paused`. |
| `#start-classic` | `<button>` inside `#overlay` whose accessible name contains `Play`. Visible in `title` and hidden in every other phase. Activating it (click or tap) does what `Enter` does in `title`. (v1.3) |
| `#continue` | `<button>` inside `#overlay`. Visible in `gameOver` and hidden in every other phase. Activating it does what `Enter` does in `gameOver`. (v1.3) |

The HUD (score, high score, level, lives) is updated at least once per rendered frame and after every `step()` call.

## 10. Non-functional requirements

- **N1.** No uncaught exceptions and no `console.error` output in any phase.

## 11. Milestones and acceptance criteria

### M1 — Foundation

- **AC-1.1** [quality] Opening `index.html` from `file://` (not in test mode) produces no page errors and no `console.error` within 2 s, and makes no requests other than `file:`, `data:` or `blob:` URLs.
- **AC-1.2** [hook-contract] `window.SparkRun` has the functions `reset`, `step`, `input`, `key`, `getState` and `debug.setPlayer`, `debug.setDrone`, `debug.setMode`, `debug.eatBits`, `debug.setScore`, `debug.setFlags`, `debug.kill`.
- **AC-1.3** [hook-contract] `getState()` contains every field of section 6 with the documented types, and returns an independent copy.
- **AC-1.4** [geometry] After `reset()`, `maze.tiles` equals the maze of 5.1 exactly, and `maze.width`/`maze.height` are 27/29.
- **AC-1.5** [geometry] `reset()` gives phase `ready`, `bitsRemaining` 233, `bitsEaten` 0, score 0, lives 3, level 1. `reset({phase:'playing', level:3, lives:5, score:1234})` honours every option.
- **AC-1.6** [timing] In test mode `tick` does not change during 500 ms of wall time; `step(10)` increases it by exactly 10.
- **AC-1.7** [timing] After `reset()`, the phase is `ready` after `step(119)` and `playing` after one more step.
- **AC-1.8** [dom] Every element of 9.1 exists with the required attributes.
- **AC-1.9** [dom] After `debug.setScore(1230)` and `step(1)`, `#score` reads `1230`; `#level` contains `1`; `#lives` has `data-lives="3"`.
- **AC-1.10** [timing] Outside test mode the page starts in phase `title`; after `Enter` it reaches `playing` within 3 s of wall time, and `tick` advances at 60 per second (±25%).
- **AC-1.11** [geometry] After `reset()`, entities match table 5.7 (positions, `dir`, states).
- **AC-1.12** [quality] The files of A2 exist; `index.html` links `css/style.css` and loads scripts from `js/` without `type="module"`; A3 holds.
