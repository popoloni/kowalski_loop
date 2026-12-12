"""Versioned Pac-Man-inspired MVP task pack (new experiment, not Raschka's suite)."""
from __future__ import annotations
import hashlib
import json

TASK_ID = "pacman-mvp-v1"
MAP = ["#########", "#P......#", "#.##.##.#", "#.......#", "#.##.##.#", "#......G#", "#########"]
TILE = 32
SYSTEM = "You are a precise JavaScript code generator. Return only the raw JavaScript requested for one named region. No Markdown, commentary, tool calls, shell commands, imports, or external dependencies."
CONTRACT = r"""One local index.html; classic inline JavaScript, no external assets.
The host supplies canvas (288x224), ctx (2D), hud (#status), restartButton (#restart), TILE=32, and a mutable window.game object with:
map: 7 strings of 9 cells (#=wall, .=pellet, P=player spawn, G=ghost spawn);
player:{x:1,y:1}, ghost:{x:7,y:5}, score:0, status:'playing', paused:false;
pellets:new Set() keyed 'x,y'; ghostEnabled:false; timer:null;
move(dx,dy), onMove(), checkContact(), tickGhost(), restart(), draw(), resetBase() initially no-ops.
openCell(x,y) is supplied and returns false for out-of-bounds or '#'.
Every region runs once, in order, in the same script. Do not redeclare game, TILE, canvas, ctx, hud, restartButton or openCell. Prefer assigning game methods. Read/write only that state and the provided DOM. No eval, Function, network, storage, navigation, modules, workers, popups or HTML/script tags. No code fences.
Future regions call methods dynamically, so install hooks on game rather than capturing old function references. State must remain readable for an external behavior test; do not add test-passing special cases.
"""
STAGES = [
    {"id":"scene", "title":"1. Static grid", "output_tokens":1536, "instructions":r"""Implement ONLY the static-scene region. Implement game.resetBase() to restore spawn positions, score=0, status='playing', paused=false and a fresh Set of pellets for every '.' in game.map. Keep ghostEnabled unchanged. Implement game.draw(): clear the canvas to black, draw blue filled wall tiles, cream pellet circles, a yellow filled player circle, and a red ghost circle ONLY when ghostEnabled is true. Use TILE coordinates and centers; update hud.textContent with score and status (and pause when true). Call resetBase() and draw() once. Do not add movement, listeners, timers or later features. The page must show the maze, pellets and player immediately."""},
    {"id":"movement", "title":"2. Movement and walls", "output_tokens":1024, "instructions":r"""Implement ONLY the movement region. game.draw() and resetBase() already work. Assign game.move(dx,dy): reject noninteger or non-cardinal steps, paused state, and status!='playing'; allow one tile only when openCell is true, update player, call game.onMove() then game.draw(), return true on movement and false otherwise. Install one keydown listener for four Arrow keys, preventing page scroll and calling game.move. No timers or unrelated features. Walls must block movement. Keypresses and direct calls use the same method."""},
    {"id":"pellets", "title":"3. Collect pellets and score", "output_tokens":768, "instructions":r"""Implement ONLY the pellet region. game.move already calls game.onMove after a legal move; game.pellets is Set of 'x,y', game.score=0. Replace game.onMove: delete a pellet at the player position once and add 10 points only on successful deletion; call game.checkContact(); if still playing and no pellets remain set status='won'. Movement already redraws. Preserve hooks and other behavior. Do not collect a nonexistent pellet at spawn, recreate the map, or install listeners."""},
    {"id":"ghost", "title":"4. One chasing ghost and loss", "output_tokens":1536, "instructions":r"""Implement ONLY the ghost region. Set game.ghostEnabled=true. Assign game.checkContact(): while playing, if player and ghost share a tile set status='lost'. Assign game.tickGhost(): if paused or not playing do nothing; otherwise move at most one traversable cardinal tile toward player, preferably using BFS shortest path on this tiny map with right/down/left/up tie order. Never cross walls. Check contact and redraw. Install exactly one setInterval calling game.tickGhost every 300ms; save handle in game.timer and clear an older game.timer before replacing. Call checkContact() and draw(). Existing game.onMove already calls game.checkContact. No changes to movement, pellets, or resetBase."""},
    {"id":"controls", "title":"5. Restart, pause and finished MVP", "output_tokens":1024, "instructions":r"""Implement ONLY the controls region. game.resetBase restores positions, score, pellet set and playing/unpaused; it preserves ghostEnabled and timer. Assign game.restart to call resetBase and draw. Wire restartButton click and R/r key to restart. Space toggles paused only while playing, prevents scroll and redraws. Keep existing arrow handler and single ghost timer; do not add another timer. Update the visible #help text to explain arrows, Space and R/Restart, +10 per pellet, win on all pellets, lose on contact. Call draw. Keep all prior milestones operational."""},
]
SCAFFOLD = """<!doctype html>
<html lang="en"><head><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; worker-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Maze Chase — local-model MVP</title>
<style>body{margin:0;min-height:100vh;display:grid;place-content:center;gap:12px;text-align:center;background:#141922;color:#eee;font:16px system-ui}canvas{border:2px solid #526480;max-width:95vw;image-rendering:pixelated}button{font:inherit;padding:8px 16px}#help{max-width:36ch}</style></head>
<body><h1>Maze Chase</h1><canvas id="game" width="288" height="224" aria-label="Maze game"></canvas><div id="status" aria-live="polite">Awaiting first milestone</div><button id="restart">Restart</button><p id="help">Build milestones in order. No external assets.</p>
<script>
'use strict';
const canvas=document.getElementById('game'),ctx=canvas.getContext('2d'),hud=document.getElementById('status'),restartButton=document.getElementById('restart'),TILE=32;
const game=window.game={map:__MAP__,player:{x:1,y:1},ghost:{x:7,y:5},score:0,status:'playing',paused:false,pellets:new Set(),ghostEnabled:false,timer:null,move:()=>false,onMove:()=>{},checkContact:()=>{},tickGhost:()=>{},restart:()=>{},draw:()=>{},resetBase:()=>{}};
function openCell(x,y){return Number.isInteger(x)&&Number.isInteger(y)&&y>=0&&y<game.map.length&&x>=0&&x<game.map[0].length&&game.map[y][x]!=='#';}
__REGIONS__
</script></body></html>
"""

def plan_markdown():
    rows=["# Maze Chase: five working MVP milestones", "", "Original Pac-Man-inspired exercise. One index.html with inline CSS/JavaScript; no ROMs, logos, sounds, libraries or remote assets.", "", "This prepared plan and the small host scaffold are supplied by the harness, not generated or scored as model work. The model supplies one executable region per milestone. Earlier accepted regions are immutable during later stages.", ""]
    checks=["Visible canvas, walls, dots and player; no page errors.", "Arrow movement advances one tile; walls block; prior visual checks still pass.", "First visit earns 10, revisit earns 0; every pellet can be collected; all collected gives won.", "Ghost moves legally; player/ghost contact gives lost; previous checks stay valid.", "Restart restores initial state; Space pauses movement/ghost; after win/loss restart works; manual browser review remains required."]
    for s,c in zip(STAGES,checks):rows.extend(["## "+s['title'],"",s['instructions'],"","Acceptance: "+c,""])
    rows.extend(["## Boundaries", "", "No Claude process, no tools advertised, no transcript or previous failed chats appended. Each call contains the task contract plus the current stage only. On a completed but invalid candidate, at most one fresh repair request uses bounded verifier feedback; the failed candidate stays on disk and is not appended to the prompt. Truncation, transport failure, context overflow and memory stop end the run; no continuation loop.", "", "A supplied browser verifier evaluates cumulative behavior and retains screenshots. It is not a security audit or a proof that every feature is correct. A 64 GiB host run is development evidence, never a simulated 16 GiB result."])
    return "\n".join(rows)+"\n"

def task_digest():
    text=json.dumps({'task':TASK_ID,'stages':STAGES,'contract':CONTRACT,'map':MAP,'scaffold':SCAFFOLD},sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()

def scaffold(regions=None):
    regions=regions or {}
    blocks=[]
    for s in STAGES:
        code=regions.get(s['id'],'// Not implemented yet.')
        blocks.append('// BEGIN '+s['id']+'\n'+code+'\n// END '+s['id'])
    return SCAFFOLD.replace('__MAP__',json.dumps(MAP)).replace('__REGIONS__','\n'.join(blocks))

def prompt(stage, previous=None, feedback=None):
    text='TASK '+TASK_ID+' / REGION '+stage['id']+'\n'+CONTRACT+'\n'+stage['instructions']
    if feedback:
        text+='\nThe previous completed candidate failed these external checks: '+json.dumps(feedback,ensure_ascii=False)[:1200]
        text+='\nGenerate a fresh complete replacement for THIS region only. The failed output and prior conversations are deliberately excluded; do not repeat commentary.'
    return [{'role':'system','content':SYSTEM},{'role':'user','content':text}]
