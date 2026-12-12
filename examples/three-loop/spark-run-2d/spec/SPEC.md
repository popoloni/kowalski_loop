# SPARK RUN — Classic 2D specification

This adaptation freezes the classic game in six milestones, M1–M6. Preserve the original 80 acceptance criteria below and the four additional automated browser/pixel criteria in M6. The accompanying maze.txt contains the same map as section 5.1 and is immutable source data. Implement only this specification. Automated acceptance and screenshot capture do not certify human visual or playability approval; that review remains pending separately.

This document is the single source of truth for the game. Code is correct when it satisfies this specification; it is accepted when the acceptance criteria in section 11 pass. Where this document is silent, choose the simplest behaviour that does not contradict it.

## 1. Product summary

SPARK RUN is an original single-player arcade maze-chase game for the browser. The player steers **Spark**, a small electric maintenance bot, through a circuit-board maze, collecting **bits** and **cores** while four security **drones** hunt it. Eating a core **overloads** the drones for a short time: they flee, and Spark can catch them for points. Clearing every bit and core completes the level; the next level is faster.

The game is original. Do not use the names, characters, artwork, maze, sounds or text of any existing commercial game.

## 2. Glossary

| Term | Meaning |
|---|---|
| tick | One fixed simulation step; 60 ticks = 1 second of game time |
| tile | One cell of the maze grid |
| bit | Small collectible on a corridor tile (`.`) |
| core | Large collectible (`o`) that starts an overload |
| collectible | A bit or a core |
| drone | Enemy. Four exist: `hunter`, `scout`, `pincer`, `drifter` |
| dock | Enclosed drone base in the centre of the maze (`=` tiles) |
| gate | The single tile (`-`) between the dock and the maze |
| overload | Period after a core is eaten in which drones are vulnerable |
| mode | Global drone behaviour outside overload: `scatter` or `chase` |
| phase | Global game state: `title`, `ready`, `playing`, `paused`, `dying`, `levelComplete`, `gameOver` |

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
| `debug.setDrone(name, props)` | `props` may contain `tileX`, `tileY` (centres the drone on that tile), `dir` and `state`. |
| `debug.setMode(mode)` | Forces `mode` (`'scatter'` or `'chase'`) and freezes the mode schedule until the next `reset`. Applying it does not reverse drones. |
| `debug.eatBits(n)` | Removes up to `n` remaining collectibles in row-major order (row 0 first, left to right) as if eaten: updates `bitsEaten`, `bitsRemaining`, release counters and the idle timer, and triggers bonus spawns and level completion. No score, no sound, no overload. |
| `debug.setScore(n)` | Sets the score. Does not award an extra life by itself. |
| `debug.setFlags(flags)` | Updates only the flags given (others keep their values). `invulnerable`: active drones cannot kill Spark. `freezeDrones`: drones do not move or change state, but targets are still computed. Flags persist until `reset`. |
| `debug.kill()` | Kills Spark as if an active drone had touched it. |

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
| `paused` | Nothing changes except `tick`. | `KeyP` or `Escape` → `playing` |
| `dying` | Nothing moves. Lasts 90 ticks. | `lives > 0` → reset positions → `ready`; `lives = 0` → `gameOver` |
| `levelComplete` | Nothing moves; maze flashes unless reduced motion. Lasts 120 ticks. | `level += 1`, restore maze, reset positions → `ready` |
| `gameOver` | Game-over overlay; high score saved. | `Enter` or `Space` → `title` |

`KeyP` or `Escape` during `playing` → `paused`. A `phase` event is logged on every phase change.

### 7.2 Collecting

- When Spark's tile holds a bit: the tile becomes a space, score +10, `bitsEaten` +1, `bitsRemaining` −1, event `bit`, sound `bit`.
- When Spark's tile holds a core: the same, but score +50, event `core`, sound `core`, and an overload starts (7.8).
- When `bitsRemaining` reaches 0: event `levelComplete`, phase `levelComplete`.

### 7.3 Drone states and the dock

- **docked**: stays on its starting dock tile (visual bobbing may be drawn but `x, y` do not change).
- **leaving**: moves at 4 tiles/s horizontally to column 13, then up through the gate to the gate exit tile (13, 10). On reaching it: state `active`, `dir = left`.
- **active**: moves through the maze following mode targets (7.4–7.6).
- **frightened**: during overload (7.8).
- **returning**: after being caught. Moves at 14 tiles/s towards target (13, 10) using the decision rule of 7.5. On reaching (13, 10): state `entering`.
- **entering**: moves at 4 tiles/s down through the gate to the dock centre (13, 13). On arrival: state `leaving` (it immediately leaves again).

**Release.** Release order is scout, pincer, drifter. A docked drone becomes `leaving` when every drone before it in the release order is no longer docked and either:

- `bitsEaten` (this level) ≥ its release threshold (table 8.4), or
- the idle timer fires: when no collectible has been eaten for 240 consecutive `playing` ticks, the first docked drone in release order is released.

The idle timer restarts (counts from 0 again) whenever a collectible is eaten, whenever any drone is released, and whenever `playing` begins after `ready`.

After Spark loses a life, thresholds no longer apply for the rest of that level. Instead the scout, pincer and drifter are released 60, 180 and 300 `playing` ticks after play resumes (the idle timer still applies).

### 7.4 Targets

Chase targets (`hero` = Spark's tile, `dirVec` = Spark's `dir` vector):

- **hunter**: `hero`.
- **scout**: `hero + 4 × dirVec`.
- **pincer**: `2 × hero − hunterTile`, where `hunterTile` is the hunter's current tile.
- **drifter**: `hero` if the Euclidean distance between the drifter's tile and `hero` is greater than 6; otherwise its scatter corner.

Scatter corners: hunter (24, −2), scout (2, −2), pincer (26, 30), drifter (0, 30).

Targets may lie outside the maze or on walls. **Overdrive** (8.6): while the hunter is in overdrive, its target is its chase target even in scatter mode.

### 7.5 Drone decision rule

At each tile centre, an `active` or `returning` drone chooses its next direction:

1. Candidates are the four directions whose neighbour tile (with tunnel wrap) is walkable for that drone (5.3), excluding the reverse of the current `dir`.
2. Choose the candidate whose neighbour tile has the smallest squared Euclidean distance to the target.
3. Break ties in the order up, left, down, right.
4. If there are no candidates, reverse.

A `frightened` drone uses the same candidate set but chooses uniformly at random with the seeded generator: `candidates[floor(rng() × candidates.length)]`, with candidates ordered up, left, down, right.

Drones never reverse except as stated in 7.6 and 7.8.

### 7.6 Mode schedule

- Modes alternate between `scatter` and `chase` according to table 8.2, starting with `scatter`. The schedule restarts at the beginning of each level and after each lost life.
- The schedule counts only `playing` ticks during which no overload is active (it is paused during overload).
- On every switch: event `modeChange`, and every `active` drone reverses (`dir` = opposite).

### 7.7 Collisions

Spark and a drone collide when they are on the same tile or their centres are less than 0.6 tiles apart.

- Drone `active` → Spark dies (unless `invulnerable`): `lives −1`, event `death`, sound `death`, phase `dying`. Overload and bonus end.
- Drone `frightened` → the drone is caught: state `returning`, score + chain value, `chainIndex` +1, event `droneEaten`, sound `droneEaten`.
- Any other state → nothing happens.

After `dying`, all entities return to their starting positions and states; collected bits stay collected.

### 7.8 Overload

- Eating a core starts (or restarts) an overload: `active = true`, `ticksLeft` = duration (table 8.3), `chainIndex = 0`. Every drone in state `active` or `frightened` becomes `frightened` and reverses. Drones in other states are unaffected.
- `ticksLeft` decreases by 1 per `playing` tick. `flashing` is true while `ticksLeft ≤ 120` (so always, if the duration is 120 or less).
- When `ticksLeft` reaches 0: `active = false`; every `frightened` drone becomes `active` (no reversal).
- Chain values: 150, 300, 600, 1200 for the 1st to 4th drone caught during one overload.

### 7.9 Bonus items

- A bonus appears on the bonus tile (13, 16) when `bitsEaten` reaches 60, and again when it reaches 150 (event `bonusSpawn`). It lasts 540 ticks (event `bonusExpired` when it times out).
- When Spark's tile is the bonus tile: score + value, event `bonusEaten`, sound `bonus`, the bonus disappears.
- The bonus disappears when Spark dies or the level is completed.
- Name and value per level: table 8.5.

### 7.10 Lives and extra life

- `lives` counts the lives left including the one in play. A new game starts with 3.
- The first time the score reaches 10,000 or more in a game: `lives +1`, `extraLifeAwarded = true`, event `extraLife`, sound `extraLife`. Only once per game.

### 7.11 High score

- `highScore` = the maximum of the stored high score and the current score, updated live.
- It is stored in `localStorage` under `sparkrun.highScore` at the latest when the game enters `gameOver`, and loaded on start-up.

## 8. Tables

### 8.1 Speeds (tiles per second)

| Level | Spark | Spark during overload | Drone | Drone frightened | Drone in tunnel zone |
|---|---|---|---|---|---|
| 1 | 7.5 | 8.0 | 7.0 | 4.5 | 3.5 |
| 2–4 | 8.5 | 9.0 | 8.0 | 5.0 | 4.0 |
| 5+ | 9.0 | 9.0 | 8.5 | 5.5 | 4.5 |

`leaving` and `entering`: 4.0. `returning`: 14.0. The tunnel-zone speed replaces the active or frightened speed while the drone's tile is in the tunnel zone. It does not apply to `returning`.

### 8.2 Mode schedule (seconds; 60 ticks per second)

| Level | Sequence |
|---|---|
| 1 | scatter 6, chase 22, scatter 6, chase 22, scatter 4, chase forever |
| 2–4 | scatter 5, chase 25, scatter 5, chase 25, scatter 3, chase forever |
| 5+ | scatter 4, chase 30, scatter 4, chase forever |

### 8.3 Overload duration (ticks)

| Level | 1 | 2 | 3 | 4 | 5 | 6–8 | 9+ |
|---|---|---|---|---|---|---|---|
| Ticks | 420 | 360 | 300 | 240 | 180 | 120 | 60 |

### 8.4 Release thresholds (`bitsEaten`)

| Level | scout | pincer | drifter |
|---|---|---|---|
| 1 | 0 | 30 | 60 |
| 2 | 0 | 0 | 40 |
| 3+ | 0 | 0 | 0 |

### 8.5 Bonus items

| Level | 1 | 2 | 3–4 | 5–6 | 7–8 | 9–10 | 11–12 | 13+ |
|---|---|---|---|---|---|---|---|---|
| Name | Battery | Capacitor | Resistor | Transistor | Diode | Relay | Coil | Processor |
| Value | 100 | 300 | 500 | 700 | 1000 | 2000 | 3000 | 5000 |

### 8.6 Overdrive

While the hunter is `active` and `bitsRemaining ≤ 20`, its speed is multiplied by 1.05; while `bitsRemaining ≤ 10`, by 1.10. The tunnel-zone speed still overrides it. Overdrive also changes the hunter's scatter target (7.4).

### 8.7 Scores

Bit 10. Core 50. Drone chain 150 / 300 / 600 / 1200. Bonus per table 8.5.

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

### 9.2 Canvas and layout

- The canvas keeps the maze aspect ratio (27:29), fits entirely inside the viewport together with the HUD at any viewport from 320×480 upwards, and is centred. The page never scrolls horizontally.
- The canvas backing store is scaled by `devicePixelRatio`: `canvas.width ≈ cssWidth × devicePixelRatio` (within 2 px). It is resized on window resize.

### 9.3 Input

- Keyboard (keydown): ArrowUp/KeyW, ArrowDown/KeyS, ArrowLeft/KeyA, ArrowRight/KeyD set `nextDir`. Enter/Space start (in `title` and `gameOver`). KeyP/Escape toggle pause. KeyM toggles mute. Default browser scrolling is prevented for arrows and Space.
- Touch: a swipe on the canvas of at least 24 CSS px sets `nextDir` to the dominant axis direction. Detect swipes with Pointer Events (`pointerdown` … `pointerup`, any `pointerType`) and set `touch-action: none` on the canvas. A `pointerdown` on a `#dpad` button sets `nextDir` to its `data-dir`.
- On-screen controls: the whole game can be played by touch alone, and the keyboard controls stay exactly as they are. Every keyboard action has an on-screen control: `#start-classic` (Enter or Space on the title), `#continue` (Enter or Space on game over), the d-pad (arrows), `#pause` (P or Escape) and `#mute` (M). The overlay's buttons receive clicks and taps (the overlay itself may let other pointer events through to the canvas). `#start-classic`, `#continue` and each d-pad button are at least 44×44 CSS px. On a 390×844 touch screen, those buttons and `#pause` lie fully inside the viewport, without scrolling, in the phases where they are visible.

### 9.4 Audio

- Sound effects are synthesised with the Web Audio API (no audio files): `bit`, `core`, `droneEaten`, `death`, `bonus`, `extraLife`, `levelComplete`.
- Every effect request sets `audio.lastSfx` to its name, whether or not it is audible.
- The `AudioContext` is created or resumed only after a user gesture. If the Web Audio API is unavailable, `audio.available = false` and the game works normally without errors.
- KeyM and `#mute` toggle `audio.muted`. The setting is stored in `localStorage` under `sparkrun.muted` (`"1"`/`"0"`) and restored on load.

### 9.5 Accessibility and motion

- If `prefers-reduced-motion: reduce` matches, `reducedMotion = true`: no maze flashing on level completion and no screen shake. Overload flashing remains (it carries game information).
- All controls are reachable by keyboard; buttons have accessible names.

## 10. Non-functional requirements

- **N1.** No uncaught exceptions and no `console.error` output in any phase.
- **N2.** `step(3600)` completes in under 1.5 s in headless Chromium.
- **N3.** Determinism: same seed and the same sequence of `input`/`step` calls give an identical `getState()`.
- **N4.** State invariants hold at every tick: `bitsRemaining` equals the number of `.` and `o` in `maze.tiles`; entity tiles are inside the maze and walkable for their state (5.3); `0 ≤ x < 27` after wrapping.
- **N5.** The game remains playable for at least 20,000 ticks of arbitrary input across several levels.

## 11. Milestones and acceptance criteria

Each criterion has an ID and a class (in brackets). A milestone is accepted when all of its criteria and all criteria of earlier milestones pass. Unless stated otherwise, tests run in test mode (`?test=1`), call `reset(...)` first, and may use `debug` functions to arrange situations. "Within N ticks" allows the event to happen on any tick up to N.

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

### M3 — Drones

- **AC-3.1** [ai] In chase mode the hunter's target is Spark's tile.
- **AC-3.2** [ai] In chase mode the scout's target is Spark's tile + 4 × Spark's direction vector, for all four directions.
- **AC-3.3** [ai] In chase mode the pincer's target is `2 × hero − hunterTile`.
- **AC-3.4** [ai] In chase mode the drifter targets Spark when farther than 6 tiles and its corner (0, 30) when 6 or fewer tiles away.
- **AC-3.5** [ai] In scatter mode the four targets are the four scatter corners.
- **AC-3.6** [ai] At a junction an active drone picks the neighbour closest to its target, never reverses, and breaks ties in the order up, left, down, right.
- **AC-3.7** [rules] During 1,500 ticks of normal play, no active drone reverses except on a tick where the mode switches.
- **AC-3.8** [timing] Level 1 schedule: scatter for the first 360 playing ticks, then chase for 1,320, then scatter again (±1 tick); `modeTicksLeft` counts down.
- **AC-3.9** [rules] At a mode switch, every drone that was active before and after the switch has reversed.
- **AC-3.10** [movement] An active drone on level 1 moves at 7.0 tiles/s (`speed` field, and path length over 60 ticks ±0.3).
- **AC-3.11** [movement] An active drone in the tunnel zone on level 1 has speed 3.5.
- **AC-3.12** [rules] Level 1 release: scout leaves within 5 playing ticks; pincer stays docked until `bitsEaten` ≥ 30 and leaves within 2 ticks after; drifter likewise at 60.
- **AC-3.13** [rules] With no collectible eaten, the pincer is released after 240 playing ticks and the drifter after a further 240 (±2).
- **AC-3.14** [rules] A leaving drone passes the gate at `x = 13` and becomes `active` with `dir = left` on (13, 10).
- **AC-3.15** [rules] Touching an active drone kills Spark: phase `dying`, lives −1, event `death`; 90 ticks later phase `ready` with entities back at their starting positions and eaten bits still eaten.
- **AC-3.16** [rules] Losing the last life leads to `gameOver` 90 ticks after death.
- **AC-3.17** [rules] During 1,500 ticks of play, drones in states `active`, `frightened` and `returning` only occupy walkable tiles (5.3).

### M4 — Overload

- **AC-4.1** [rules] Eating a core starts an overload: `active`, `ticksLeft` = 420 on level 1, active drones become `frightened` and reverse.
- **AC-4.2** [movement] Frightened drones on level 1 have speed 4.5 and `target = null`; Spark's speed is 8.0 during overload.
- **AC-4.3** [ai] Frightened movement is deterministic for a given seed.
- **AC-4.4** [timing] `flashing` is false while `ticksLeft > 120` and true while `ticksLeft ≤ 120`.
- **AC-4.5** [rules] When the overload ends, frightened drones become `active`, and the mode schedule did not advance during the overload.
- **AC-4.6** [scoring] Catching four frightened drones in one overload scores 150, 300, 600 and 1200; each becomes `returning` with target (13, 10) and speed 14.
- **AC-4.7** [rules] A returning drone goes back through the gate (`entering`), then `leaving`, then `active`, within 15 s.
- **AC-4.8** [rules] Touching a frightened or returning drone never kills Spark.
- **AC-4.9** [scoring] A second core during an overload restarts the duration and resets the chain to 150.
- **AC-4.10** [timing] Overload duration follows table 8.3 for levels 2, 3, 4, 5, 6, 8, 9 and 12.
- **AC-4.11** [rules] Docked drones stay `docked` when an overload starts.

### M5 — Progression

- **AC-5.1** [scoring] The bonus appears when `bitsEaten` reaches 60 (not at 59) as `{ name: 'Battery', value: 100, tileX: 13, tileY: 16, ticksLeft: 540 }`.
- **AC-5.2** [scoring] A second bonus appears when `bitsEaten` reaches 150.
- **AC-5.3** [timing] The bonus disappears after 540 ticks with a `bonusExpired` event.
- **AC-5.4** [scoring] Spark reaching the bonus tile scores its value, removes it, and logs `bonusEaten`.
- **AC-5.5** [scoring] Bonus name and value follow table 8.5 for levels 1, 2, 3, 4, 5, 7, 9, 11, 13 and 20.
- **AC-5.6** [scoring] Reaching 10,000 points awards one extra life (`extraLife` event, `extraLifeAwarded`); reaching 20,000 does not award another.
- **AC-5.7** [movement] Speeds follow table 8.1 on levels 1, 2, 4, 5 and 9 for Spark, active drones, frightened drones and the tunnel zone.
- **AC-5.8** [rules] The mode schedule follows table 8.2 on levels 2 and 5, including `modeTicksLeft = -1` in the final chase.
- **AC-5.9** [rules] Release thresholds follow table 8.4 on levels 2 and 3.
- **AC-5.10** [rules] Overdrive: with ≤ 20 collectibles left the hunter's speed is 7.35 on level 1, with ≤ 10 it is 7.7, and in scatter mode its target is Spark's tile.
- **AC-5.11** [rules] After a lost life, docked drones are released 60, 180 and 300 playing ticks after play resumes (±2).
- **AC-5.12** [rules] A new level keeps the score, restores the maze and uses that level's tables.

### M6 — Shell, audio, input and accessibility

- **AC-6.1** [dom] Outside test mode the page opens in `title` with the title overlay; `Enter` shows `READY`; in `playing` the overlay is hidden.
- **AC-6.2** [input] Real keyboard events (arrows and WASD) set `nextDir`.
- **AC-6.3** [dom] `KeyP` pauses (overlay `PAUSED`, nothing moves, mode timer frozen, `#pause` `aria-pressed="true"`); `KeyP` or `Escape` resumes.
- **AC-6.4** [audio] `KeyM` toggles `audio.muted` and `#mute` `aria-pressed`; the setting survives a reload.
- **AC-6.5** [audio] `audio.lastSfx` becomes `bit`, `core`, `droneEaten` and `death` when those events happen.
- **AC-6.6** [audio] Without Web Audio support the page loads and plays without errors and reports `audio.available = false`.
- **AC-6.7** [persistence] After a game over with 5,000 points, `localStorage['sparkrun.highScore']` is `5000`, and after a reload `highScore` and `#high-score` show 5000.
- **AC-6.8** [dom] In `gameOver`, `Enter` goes to `title`; `Enter` again starts a new game (score 0, lives 3, level 1).
- **AC-6.9** [a11y] `#announcer` announces `Ready`, `Paused` and `Game over`.
- **AC-6.10** [a11y] With reduced motion emulated, `reducedMotion` is true.
- **AC-6.11** [input] On a touch device the d-pad is visible and pressing a button sets `nextDir`; a swipe on the canvas sets `nextDir`.
- **AC-6.12** [dom] At 390×844 and 1440×900 the canvas lies fully inside the viewport, there is no horizontal scroll, and with `devicePixelRatio` 2 the backing store is about twice the CSS size.
- **AC-6.13** [quality] `step(3600)` completes in under 1.5 s.
- **AC-6.14** [quality] 20,000 ticks of random input across several levels raise no errors, and the invariants of N4 hold throughout.
- **AC-6.15** [input] (v1.3) In `title`, `#start-classic` is a visible `<button>` inside `#overlay`, at least 44×44 CSS px, with an accessible name containing `Play`; clicking it starts a new game (phase `ready`, score 0, lives 3, level 1) and it is hidden in `playing`. In `gameOver`, `#continue` is visible and clicking it returns to `title`. `Enter` still does both.
- **AC-6.16** [input] (v1.3) On a 390×844 touch screen a whole game can be played by tapping alone: `#start-classic`, the four d-pad buttons, `#pause` and `#continue` lie fully inside the viewport when visible, and tapping them starts the game, steers Spark, pauses and resumes, and returns from game over to the title.

- **AC-6.17** [render] At desktop 1440×900 and touch-phone 390×844, the actual 2D canvas visibly renders the section 4 wall, bit, core, Spark and four drone colours in a deterministic arranged scene. Pixel samples must come from the rendered canvas, not reported state. Save screenshots as external verification evidence.
- **AC-6.18** [render] In a deterministic corridor scene, directing Spark left and stepping 8–16 ticks moves Spark's coloured pixels left and reduces visible bit pixels as collectibles are consumed. The changed pixels and collectible counts must agree with the simulation. Preserve normal rendering; do not substitute a special verification image.
- **AC-6.19** [playtest] At desktop 1440×900, an automated playtest uses real keyboard input to start from the title, reach playing, move/collect, pause and resume. It may read getState() to observe results but cannot call reset, step, input, key or debug helpers to drive this playtest. Capture screenshots; fail on page or console errors. This is machine evidence, with human visual/playability review still pending.
- **AC-6.20** [playtest] At touch-phone 390×844, an automated playtest uses real taps on start, d-pad and pause/resume controls to start from the title, move/collect and pause/resume. It may read getState() but cannot call state-changing test hooks. Capture screenshots; fail on page or console errors. This is machine evidence, with human visual/playability review still pending.

## 12. Out of scope

Intermission animations, multiplayer, an attract-mode demo, online leaderboards, and gamepad support.

