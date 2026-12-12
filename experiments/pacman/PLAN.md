# Maze Chase: five working MVP milestones

Original Pac-Man-inspired exercise. One index.html with inline CSS/JavaScript; no ROMs, logos, sounds, libraries or remote assets.

This prepared plan and the small host scaffold are supplied by the harness, not generated or scored as model work. The model supplies one executable region per milestone. Earlier accepted regions are immutable during later stages.

## 1. Static grid

Implement ONLY the static-scene region. Implement game.resetBase() to restore spawn positions, score=0, status='playing', paused=false and a fresh Set of pellets for every '.' in game.map. Keep ghostEnabled unchanged. Implement game.draw(): clear the canvas to black, draw blue filled wall tiles, cream pellet circles, a yellow filled player circle, and a red ghost circle ONLY when ghostEnabled is true. Use TILE coordinates and centers; update hud.textContent with score and status (and pause when true). Call resetBase() and draw() once. Do not add movement, listeners, timers or later features. The page must show the maze, pellets and player immediately.

Acceptance: Visible canvas, walls, dots and player; no page errors.

## 2. Movement and walls

Implement ONLY the movement region. game.draw() and resetBase() already work. Assign game.move(dx,dy): reject noninteger or non-cardinal steps, paused state, and status!='playing'; allow one tile only when openCell is true, update player, call game.onMove() then game.draw(), return true on movement and false otherwise. Install one keydown listener for four Arrow keys, preventing page scroll and calling game.move. No timers or unrelated features. Walls must block movement. Keypresses and direct calls use the same method.

Acceptance: Arrow movement advances one tile; walls block; prior visual checks still pass.

## 3. Collect pellets and score

Implement ONLY the pellet region. game.move already calls game.onMove after a legal move; game.pellets is Set of 'x,y', game.score=0. Replace game.onMove: delete a pellet at the player position once and add 10 points only on successful deletion; call game.checkContact(); if still playing and no pellets remain set status='won'. Movement already redraws. Preserve hooks and other behavior. Do not collect a nonexistent pellet at spawn, recreate the map, or install listeners.

Acceptance: First visit earns 10, revisit earns 0; every pellet can be collected; all collected gives won.

## 4. One chasing ghost and loss

Implement ONLY the ghost region. Set game.ghostEnabled=true. Assign game.checkContact(): while playing, if player and ghost share a tile set status='lost'. Assign game.tickGhost(): if paused or not playing do nothing; otherwise move at most one traversable cardinal tile toward player, preferably using BFS shortest path on this tiny map with right/down/left/up tie order. Never cross walls. Check contact and redraw. Install exactly one setInterval calling game.tickGhost every 300ms; save handle in game.timer and clear an older game.timer before replacing. Call checkContact() and draw(). Existing game.onMove already calls game.checkContact. No changes to movement, pellets, or resetBase.

Acceptance: Ghost moves legally; player/ghost contact gives lost; previous checks stay valid.

## 5. Restart, pause and finished MVP

Implement ONLY the controls region. game.resetBase restores positions, score, pellet set and playing/unpaused; it preserves ghostEnabled and timer. Assign game.restart to call resetBase and draw. Wire restartButton click and R/r key to restart. Space toggles paused only while playing, prevents scroll and redraws. Keep existing arrow handler and single ghost timer; do not add another timer. Update the visible #help text to explain arrows, Space and R/Restart, +10 per pellet, win on all pellets, lose on contact. Call draw. Keep all prior milestones operational.

Acceptance: Restart restores initial state; Space pauses movement/ghost; after win/loss restart works; manual browser review remains required.

## Boundaries

No Claude process, no tools advertised, no transcript or previous failed chats appended. Each call contains the task contract plus the current stage only. On a completed but invalid candidate, at most one fresh repair request uses bounded verifier feedback; the failed candidate stays on disk and is not appended to the prompt. Truncation, transport failure, context overflow and memory stop end the run; no continuation loop.

A supplied browser verifier evaluates cumulative behavior and retains screenshots. It is not a security audit or a proof that every feature is correct. A 64 GiB host run is development evidence, never a simulated 16 GiB result.
