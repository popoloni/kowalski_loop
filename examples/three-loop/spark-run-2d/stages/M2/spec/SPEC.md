# SPARK RUN — M2 cumulative stage

This is the complete working specification for M1, M2 only. The current addition is Spark movement and collection. Preserve the previously accepted product; extend it rather than restarting it. The acceptance criteria below are unchanged from the canonical contract.

Implement the requirements of the current stage and keep earlier criteria passing. Future gameplay is outside this stage. Do not search for another specification or read outside the workspace. Section numbers are retained for traceability; references to a section absent here identify deferred behaviour, not a request to implement it.

Interface names and state fields are declared before all gameplay exists. Keep their types and reset values coherent. Deferred effects must not be fabricated as working features or accepted results. Real game state, DOM and clocks must satisfy this stage; do not detect tests or manufacture verifier output.

Shared API rows and numeric tables may mention deferred effects. Implement their effects only where the game-rule sections and cumulative criteria in this stage require them. Preserve all already accepted behaviour.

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

### 5.3 Walkability

- Spark may occupy `.`, `o` and space tiles. Never `#`, `-` or `=`.
- Drones in states `active`, `frightened` and `returning` may occupy `.`, `o` and space tiles. Only drones in states `docked`, `leaving` and `entering` may occupy `-` and `=` tiles.

### 5.4 Tunnel

Row 13 is open at both edges. An entity moving left past `x < -0.5` reappears at `x + 27`; moving right past `x ≥ 26.5` reappears at `x − 27`. The **tunnel zone** is row 13, columns 0–4 and 22–26.

### 5.5 Movement

- Each tick an entity moves `speed / 60` tiles in its direction (speed in tiles per second, section 8).
- Turns happen only at tile centres. When an entity reaches or crosses a tile centre during a tick, it is placed exactly on the centre, makes its decision (5.6 for Spark, 7.5 for drones), and continues with the remaining distance of that tick in the chosen direction. Movement therefore averages exactly `speed` tiles per second along any path.
- An entity placed exactly on a tile centre (by reset or by `debug`) makes its decision on its next tick.

### 5.6 Spark's decisions

- `nextDir` is the buffered desired direction set by input. It persists until it is applied or replaced.
- At a tile centre: if `nextDir` is set and the neighbour in that direction is walkable, Spark turns (`dir = nextDir`, `nextDir = null`). Otherwise, if the neighbour in `dir` is walkable, Spark continues. Otherwise Spark stops on the centre: `moving = false`, `dir` keeps its last value.
- If `nextDir` is the opposite of `dir`, Spark reverses immediately, anywhere, without waiting for a centre.
- A stopped Spark starts moving as soon as `nextDir` points to a walkable neighbour.
- At the start of every `playing` period after `ready`, Spark is at `(13, 22)` with `dir = left` and moves left.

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
| `input(dir)` | Same effect as the player pressing a direction: `dir` is `'up'`, `'down'`, `'left'`, `'right'` or `null` (clears `nextDir`). |
| `key(code)` | Same effect as a keydown with `KeyboardEvent.code` = `code` (for example `'Enter'`, `'Space'`, `'KeyP'`, `'Escape'`, `'KeyM'`, `'ArrowUp'`, `'KeyW'`). |
| `getState()` | Returns a deep copy, as plain JSON-compatible data, of the state described below. Mutating it has no effect on the game. |
| `debug.setPlayer(tileX, tileY, dir)` | Places Spark centred on the tile with that `dir`; `nextDir = null`. |
| `debug.eatBits(n)` | Removes up to `n` remaining collectibles in row-major order (row 0 first, left to right) as if eaten: updates `bitsEaten`, `bitsRemaining`, release counters and the idle timer, and triggers bonus spawns and level completion. No score, no sound, no overload. |
| `debug.setScore(n)` | Sets the score. Does not award an extra life by itself. |
| `debug.setFlags(flags)` | Updates only the flags given (others keep their values). `invulnerable`: active drones cannot kill Spark. `freezeDrones`: drones do not move or change state, but targets are still computed. Flags persist until `reset`. |

Also expose these callable interface signatures now; their gameplay effects are deferred until their rules and criteria are introduced: `debug.setDrone(name, props)`, `debug.setMode(mode)`, `debug.kill()`.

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
| `levelComplete` | Nothing moves; maze flashes unless reduced motion. Lasts 120 ticks. | `level += 1`, restore maze, reset positions → `ready` |

Other phase names remain valid state-schema values; transitions not described here are deferred.

### 7.2 Collecting

- When Spark's tile holds a bit: the tile becomes a space, score +10, `bitsEaten` +1, `bitsRemaining` −1, event `bit`, sound `bit`.
- When Spark's tile holds a core: the same, but score +50, event `core`, sound `core`, and an overload starts (7.8).
- When `bitsRemaining` reaches 0: event `levelComplete`, phase `levelComplete`.

## 8. Tables

### 8.1 Speeds (tiles per second)

| Level | Spark | Spark during overload | Drone | Drone frightened | Drone in tunnel zone |
|---|---|---|---|---|---|
| 1 | 7.5 | 8.0 | 7.0 | 4.5 | 3.5 |
| 2–4 | 8.5 | 9.0 | 8.0 | 5.0 | 4.0 |
| 5+ | 9.0 | 9.0 | 8.5 | 5.5 | 4.5 |

`leaving` and `entering`: 4.0. `returning`: 14.0. The tunnel-zone speed replaces the active or frightened speed while the drone's tile is in the tunnel zone. It does not apply to `returning`.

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

- **N3.** Determinism: same seed and the same sequence of `input`/`step` calls give an identical `getState()`.

- **N4.** State invariants hold at every tick: `bitsRemaining` equals the number of `.` and `o` in `maze.tiles`; entity tiles are inside the maze and walkable for their state (5.3); `0 ≤ x < 27` after wrapping.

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

### M2 — Spark

- **AC-2.1** [movement] Moving left from (20, 4) on level 1 for 60 ticks moves Spark 7.5 tiles (±0.25) and keeps `y = 4`.
- **AC-2.2** [movement] Spark moving left from (1, 4) stays at `x = 1` with `moving = false`.
- **AC-2.3** [movement] From (8, 4) moving left with `nextDir = down` set immediately, Spark turns down at column 5 (`x = 5` exactly, `y > 4`, `dir = down`) within 60 ticks.
- **AC-2.4** [movement] `input` of the opposite direction reverses Spark on the next tick, away from tile centres.
- **AC-2.5** [movement] From (2, 13) moving left, Spark wraps through the tunnel within 60 ticks (`x > 20`, `y = 13`) and `tileX` always stays within 0–26.
- **AC-2.6** [movement] Spark on (13, 10) with `nextDir = down` never enters the gate.
- **AC-2.7** [scoring] Each bit Spark passes is removed and adds exactly 10 points; `bitsEaten` and `bitsRemaining` change accordingly.
- **AC-2.8** [scoring] Eating the core at (1, 2) adds 50 points, removes it, and logs a `core` event.
- **AC-2.9** [scoring] During 600 ticks of play with changing inputs, `bitsRemaining` always equals the number of `.` and `o` in `maze.tiles`.
- **AC-2.10** [rules] Eating the last collectible gives phase `levelComplete`; 120 ticks later the level is 2, the phase is `ready`, the maze is restored (233), and score and lives are kept.
- **AC-2.11** [timing] Two fresh pages with the same seed and the same `input`/`step` script produce identical `getState()` after 1,200 ticks.
- **AC-2.12** [movement] Spark's speed while moving is 7.5 on level 1, 8.5 on level 2 and 9.0 on level 5.
