import { readFileSync, existsSync, readdirSync, statSync } from 'node:fs';
import path from 'node:path';
import { MAZE, NAMES, assert, eq, near, drone } from './lib.mjs';

const PHASES = ['title', 'ready', 'playing', 'paused', 'dying', 'levelComplete', 'gameOver'];
const DIRS = ['up', 'down', 'left', 'right'];
const STATES = ['docked', 'leaving', 'active', 'frightened', 'returning', 'entering'];
const isInt = v => Number.isInteger(v);
const isNum = v => typeof v === 'number' && Number.isFinite(v);

function checkShape(s, where) {
  const bad = [];
  const need = (cond, field) => { if (!cond) bad.push(field); };
  need(PHASES.includes(s.phase), 'phase');
  for (const f of ['tick', 'level', 'score', 'highScore', 'lives', 'bitsEaten', 'bitsRemaining', 'modeTicksLeft']) need(isInt(s[f]), f);
  need(typeof s.extraLifeAwarded === 'boolean', 'extraLifeAwarded');
  need(s.maze && s.maze.width === 27 && s.maze.height === 29 && Array.isArray(s.maze.tiles) && s.maze.tiles.length === 29 && s.maze.tiles.every(t => typeof t === 'string' && t.length === 27), 'maze');
  const p = s.player || {};
  need(isNum(p.x) && isNum(p.y) && isInt(p.tileX) && isInt(p.tileY), 'player.x/y/tileX/tileY');
  need(DIRS.includes(p.dir), 'player.dir'); need(p.nextDir === null || DIRS.includes(p.nextDir), 'player.nextDir');
  need(typeof p.moving === 'boolean', 'player.moving'); need(isNum(p.speed), 'player.speed');
  need(Array.isArray(s.drones) && s.drones.length === 4 && s.drones.map(d => d.name).join() === NAMES.join(), 'drones (4, ordered hunter,scout,pincer,drifter)');
  for (const d of s.drones || []) {
    need(isNum(d.x) && isNum(d.y) && isInt(d.tileX) && isInt(d.tileY), `drones[${d.name}].x/y/tileX/tileY`);
    need(DIRS.includes(d.dir), `drones[${d.name}].dir`); need(STATES.includes(d.state), `drones[${d.name}].state`);
    need(d.target === null || (d.target && isInt(d.target.x) && isInt(d.target.y)), `drones[${d.name}].target`);
    need(isNum(d.speed), `drones[${d.name}].speed`);
  }
  need(['scatter', 'chase'].includes(s.mode), 'mode');
  const o = s.overload || {};
  need(typeof o.active === 'boolean' && isInt(o.ticksLeft) && typeof o.flashing === 'boolean' && isInt(o.chainIndex), 'overload');
  need(s.bonus === null || (s.bonus && typeof s.bonus.name === 'string' && isInt(s.bonus.value) && isInt(s.bonus.tileX) && isInt(s.bonus.tileY) && isInt(s.bonus.ticksLeft)), 'bonus');
  const a = s.audio || {};
  need(typeof a.available === 'boolean' && typeof a.muted === 'boolean' && (a.lastSfx === null || typeof a.lastSfx === 'string'), 'audio');
  need(typeof s.reducedMotion === 'boolean', 'reducedMotion');
  need(Array.isArray(s.events) && s.events.every(e => e && isInt(e.tick) && typeof e.type === 'string'), 'events');
  assert(!bad.length, `getState() ${where}: missing or wrongly typed field(s): ${bad.join(', ')}`);
}

export default [
  { id: 'AC-1.1', cls: 'quality', title: 'file:// load without errors or network', async run(t) {
    const g = await t.open({ test: false });
    await g.page.waitForTimeout(2000);
    assert(!g.errors.length, 'errors while loading: ' + g.errors.slice(0, 3).join(' | '));
    const bad = g.requests.filter(u => !/^(file|data|blob|about):/.test(u));
    assert(!bad.length, 'non-local requests: ' + bad.slice(0, 3).join(', '));
  } },
  { id: 'AC-1.2', cls: 'hook-contract', title: 'hook functions exist', async run(t) {
    const g = await t.open();
    const missing = await g.page.evaluate(() => {
      const S = window.SparkRun, m = [];
      for (const f of ['reset', 'step', 'input', 'key', 'getState']) if (typeof S[f] !== 'function') m.push(f);
      for (const f of ['setPlayer', 'setDrone', 'setMode', 'eatBits', 'setScore', 'setFlags', 'kill']) if (!S.debug || typeof S.debug[f] !== 'function') m.push('debug.' + f);
      return m;
    });
    assert(!missing.length, 'missing hook functions: ' + missing.join(', '));
  } },
  { id: 'AC-1.3', cls: 'hook-contract', title: 'state shape and copy semantics', async run(t) {
    const g = await t.open();
    checkShape(await g.reset(), 'after reset()');
    await g.reset({ phase: 'playing' });
    await g.dbg('setFlags', { invulnerable: true });
    checkShape(await g.step(30), 'after 30 playing ticks');
    const same = await g.page.evaluate(() => {
      const a = window.SparkRun.getState(); a.player.x = 999; a.maze.tiles[1] = 'x'; a.drones[0].x = 999; a.score = -5;
      const b = window.SparkRun.getState();
      return b.player.x !== 999 && b.maze.tiles[1] !== 'x' && b.drones[0].x !== 999 && b.score !== -5;
    });
    assert(same, 'mutating the object returned by getState() changed the game state (must be a deep copy)');
  } },
  { id: 'AC-1.4', cls: 'geometry', title: 'maze matches spec', async run(t) {
    const g = await t.open();
    const s = await g.reset();
    eq([s.maze.width, s.maze.height], [27, 29], 'maze size');
    for (let r = 0; r < 29; r++) eq(s.maze.tiles[r], MAZE[r], `maze row ${r}`);
  } },
  { id: 'AC-1.5', cls: 'geometry', title: 'reset defaults and options', async run(t) {
    const g = await t.open();
    const s = await g.reset();
    eq([s.phase, s.bitsRemaining, s.bitsEaten, s.score, s.lives, s.level], ['ready', 233, 0, 0, 3, 1], 'reset() [phase,bitsRemaining,bitsEaten,score,lives,level]');
    const o = await g.reset({ phase: 'playing', level: 3, lives: 5, score: 1234 });
    eq([o.phase, o.level, o.lives, o.score], ['playing', 3, 5, 1234], 'reset({phase:"playing",level:3,lives:5,score:1234})');
  } },
  { id: 'AC-1.6', cls: 'timing', title: 'test mode only advances via step', async run(t) {
    const g = await t.open();
    const a = await g.reset({ phase: 'playing' });
    await g.page.waitForTimeout(500);
    const b = await g.state();
    eq(b.tick, a.tick, 'tick changed without step() in test mode');
    const c = await g.step(10);
    eq(c.tick - b.tick, 10, 'tick increase after step(10)');
  } },
  { id: 'AC-1.7', cls: 'timing', title: 'ready lasts 120 ticks', async run(t) {
    const g = await t.open();
    await g.reset();
    eq((await g.step(119)).phase, 'ready', 'phase after reset()+step(119)');
    eq((await g.step(1)).phase, 'playing', 'phase after 120 ticks');
    const title = await g.reset({ phase: 'title' });
    const waited = await g.step(240);
    eq(waited.phase, 'title', 'title must wait for Enter after step(240)');
    eq(waited.tick - title.tick, 240, 'title tick increase after step(240)');
    await g.key('Enter');
    eq((await g.state()).phase, 'ready', 'Enter from title starts ready');
    eq((await g.step(119)).phase, 'ready', 'ready after 119 ticks regardless of prior title ticks');
    eq((await g.step(1)).phase, 'playing', 'playing after 120 ready ticks following title');
  } },
  { id: 'AC-1.8', cls: 'dom', title: 'DOM contract', async run(t) {
    const g = await t.open();
    const bad = await g.page.evaluate(() => {
      const m = [], q = s => document.querySelector(s);
      const c = q('#game');
      if (!c || c.tagName !== 'CANVAS') m.push('#game canvas'); else {
        if (c.getAttribute('role') !== 'img') m.push('#game role="img"');
        if (!(c.getAttribute('aria-label') || '').trim()) m.push('#game aria-label');
      }
      for (const s of ['#score', '#high-score', '#level', '#lives', '#overlay']) if (!q(s)) m.push(s);
      const an = q('#announcer'); if (!an || an.getAttribute('aria-live') !== 'polite') m.push('#announcer aria-live="polite"');
      const dirs = [...document.querySelectorAll('#dpad button[data-dir]')];
      const set = new Set(dirs.map(b => b.dataset.dir));
      if (!['up', 'down', 'left', 'right'].every(d => set.has(d))) m.push('#dpad buttons data-dir up/down/left/right');
      if (dirs.some(b => !(b.getAttribute('aria-label') || '').trim())) m.push('#dpad button aria-label');
      for (const s of ['#mute', '#pause']) { const b = q(s); if (!b || b.tagName !== 'BUTTON') m.push(s + ' button'); }
      return m;
    });
    assert(!bad.length, 'DOM contract not met: ' + bad.join(', '));
  } },
  { id: 'AC-1.9', cls: 'dom', title: 'HUD reflects state', async run(t) {
    const g = await t.open();
    await g.reset();
    await g.dbg('setScore', 1230);
    await g.step(1);
    const hud = await g.page.evaluate(() => ({ score: document.querySelector('#score')?.textContent.trim(), level: document.querySelector('#level')?.textContent, lives: document.querySelector('#lives')?.getAttribute('data-lives') }));
    eq(hud.score, '1230', '#score text');
    assert(/1/.test(hud.level || ''), `#level should contain "1", got ${JSON.stringify(hud.level)}`);
    eq(hud.lives, '3', '#lives data-lives');
  } },
  { id: 'AC-1.10', cls: 'timing', title: 'real-time play from title', async run(t) {
    const g = await t.open({ test: false });
    const title = await g.state();
    eq(title.phase, 'title', 'initial phase outside test mode');
    const titleStart = Date.now();
    await g.page.waitForTimeout(2300);
    const waited = await g.state();
    eq(waited.phase, 'title', 'title must not start itself during 2300 ms without Enter');
    const titleSecs = (Date.now() - titleStart) / 1000;
    const titleRate = (waited.tick - title.tick) / titleSecs;
    assert(titleRate >= 45 && titleRate <= 75, `title tick rate ${titleRate.toFixed(1)}/s, expected 60 ±25% in every phase`);
    await g.page.keyboard.press('Enter');
    const t0 = Date.now(); let ph = '';
    await g.page.waitForTimeout(100);
    eq((await g.state()).phase, 'ready', 'ready must not be skipped after waiting on title');
    await g.page.waitForTimeout(900);
    eq((await g.state()).phase, 'ready', 'ready must still be active about 1 s after Enter; prior title elapsed time must not shorten it');
    while (Date.now() - t0 < 3500) { ph = (await g.state()).phase; if (ph === 'playing') break; await g.page.waitForTimeout(100); }
    eq(ph, 'playing', 'phase within 3 s of Enter');
    await g.dbg('setFlags', { invulnerable: true });
    const a = (await g.state()).tick; const w0 = Date.now();
    await g.page.waitForTimeout(1000);
    const b = (await g.state()).tick; const secs = (Date.now() - w0) / 1000;
    const rate = (b - a) / secs;
    assert(rate >= 45 && rate <= 75, `real-time tick rate ${rate.toFixed(1)}/s, expected 60 ±25%`);
  } },
  { id: 'AC-1.11', cls: 'geometry', title: 'starting positions', async run(t) {
    const g = await t.open();
    const s = await g.reset();
    eq([s.player.x, s.player.y, s.player.dir], [13, 22, 'left'], 'Spark [x,y,dir]');
    const exp = { hunter: [13, 10, 'left', 'active'], scout: [13, 13, 'up', 'docked'], pincer: [11, 13, 'up', 'docked'], drifter: [15, 13, 'up', 'docked'] };
    for (const n of NAMES) { const d = drone(s, n); eq([d.x, d.y, d.dir, d.state], exp[n], `${n} [x,y,dir,state]`); }
  } },
  { id: 'AC-1.12', cls: 'quality', title: 'files and no external URLs', async run(t) {
    const dir = t.gameDir;
    assert(existsSync(path.join(dir, 'index.html')), 'index.html missing');
    assert(existsSync(path.join(dir, 'css', 'style.css')), 'css/style.css missing');
    const js = existsSync(path.join(dir, 'js')) ? readdirSync(path.join(dir, 'js')).filter(f => f.endsWith('.js')) : [];
    assert(js.length > 0, 'no js/*.js files');
    const html = readFileSync(path.join(dir, 'index.html'), 'utf8');
    assert(/<link[^>]+href=["']\.?\/?css\/style\.css["']/i.test(html), 'index.html does not link css/style.css');
    const scripts = [...html.matchAll(/<script\b[^>]*>/gi)].map(m => m[0]);
    assert(scripts.some(s => /src=["']\.?\/?js\//i.test(s)), 'index.html loads no script from js/');
    assert(!scripts.some(s => /type=["']module["']/i.test(s)), 'type="module" scripts are not allowed (file:// must work)');
    const walk = d => readdirSync(d).flatMap(f => { const p = path.join(d, f); return statSync(p).isDirectory() ? walk(p) : [p]; });
    const files = [path.join(dir, 'index.html'), ...walk(path.join(dir, 'css')), ...walk(path.join(dir, 'js'))];
    for (const f of files) {
      const txt = readFileSync(f, 'utf8').replaceAll('http://www.w3.org/2000/svg', '');
      assert(!/https?:\/\//i.test(txt), `external URL found in ${path.relative(dir, f)}`);
    }
  } },
];
