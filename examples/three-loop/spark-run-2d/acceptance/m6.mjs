import { assert, eq, near, drone, NAMES, OPP, PARK, PHONE, ui, shown, control, inViewport, press } from './lib.mjs';
import { installAudioProbe, beginAudioObservation, assertSynthesizedAudio } from './audio.mjs';

const overlay = g => g.page.evaluate(() => {
  const o = document.querySelector('#overlay');
  if (!o) return { visible: false, text: '' };
  const cs = getComputedStyle(o), r = o.getBoundingClientRect();
  const visible = !o.hidden && cs.display !== 'none' && cs.visibility !== 'hidden' && Number(cs.opacity) > 0 && r.width > 0 && r.height > 0;
  return { visible, text: (o.innerText || o.textContent || '').toUpperCase() };
});
const attr = (g, sel, a) => g.page.evaluate(([s, a]) => document.querySelector(s)?.getAttribute(a), [sel, a]);
const announcer = g => g.page.evaluate(() => (document.querySelector('#announcer')?.textContent || '').toLowerCase());

export async function assertTouchDirections(g) {
  for (const dir of ['up', 'down', 'left', 'right']) {
    const selector = `#dpad button[data-dir="${dir}"]`;
    inViewport(await control(g, selector, { phase: 'playing' }), `the d-pad's ${dir} button`);
    // An inert button must not pass because Spark already faced its direction.
    await g.dbg('setPlayer', 20, 4, OPP[dir]);
    await g.input(null);
    await press(g, selector, 'tap');
    const s = await g.state();
    assert(s.player.nextDir === dir || s.player.dir === dir,
      `tapping the d-pad's ${dir} button must set player.nextDir to ${dir}; found nextDir=${s.player.nextDir} dir=${s.player.dir}`);
  }
}

export default [
  { id: 'AC-6.1', cls: 'dom', title: 'title, ready and playing overlays', async run(t) {
    const g = await t.open({ test: false });
    eq((await g.state()).phase, 'title', 'initial phase');
    let o = await overlay(g);
    assert(o.visible && o.text.includes('SPARK RUN') && o.text.includes('ENTER'), `title overlay should be visible and contain "SPARK RUN" and "ENTER"; visible=${o.visible} text=${JSON.stringify(o.text.slice(0, 80))}`);
    await g.page.keyboard.press('Enter');
    await g.page.waitForTimeout(300);
    o = await overlay(g);
    assert(o.visible && o.text.includes('READY'), `ready overlay should show READY; visible=${o.visible} text=${JSON.stringify(o.text.slice(0, 80))}`);
    const t0 = Date.now();
    while ((await g.state()).phase !== 'playing' && Date.now() - t0 < 3500) await g.page.waitForTimeout(100);
    await g.page.waitForTimeout(150);
    o = await overlay(g);
    assert(!o.visible, 'overlay should be hidden while playing');
  } },
  { id: 'AC-6.2', cls: 'input', title: 'keyboard sets nextDir', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true, freezeDrones: true });
    const keys = { ArrowUp: 'up', KeyW: 'up', ArrowDown: 'down', KeyS: 'down', ArrowLeft: 'left', KeyA: 'left', ArrowRight: 'right', KeyD: 'right' };
    for (const [k, d] of Object.entries(keys)) {
      // Start facing a different direction so an ignored key cannot pass by
      // matching the unchanged direction (especially ArrowLeft and KeyA).
      await g.dbg('setPlayer', 20, 4, OPP[d]);
      await g.input(null);
      await g.page.keyboard.press(k);
      const s = await g.state();
      assert(s.player.nextDir === d || s.player.dir === d, `key ${k} should set nextDir (or dir) to ${d}; got nextDir=${s.player.nextDir} dir=${s.player.dir}`);
    }
  } },
  { id: 'AC-6.3', cls: 'dom', title: 'pause and resume', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.step(10);
    await g.page.keyboard.press('KeyP');
    const a = await g.state();
    eq(a.phase, 'paused', 'phase after KeyP');
    const b = await g.step(60);
    eq(b.tick, a.tick + 60, 'global tick advances during pause');
    eq([b.player.x, b.player.y, b.drones.map(d => [d.x, d.y]), b.modeTicksLeft], [a.player.x, a.player.y, a.drones.map(d => [d.x, d.y]), a.modeTicksLeft], 'positions and modeTicksLeft while paused');
    const o = await overlay(g);
    assert(o.visible && o.text.includes('PAUSED'), `pause overlay should show PAUSED; visible=${o.visible}`);
    eq(await attr(g, '#pause', 'aria-pressed'), 'true', '#pause aria-pressed while paused');
    await g.page.keyboard.press('Escape');
    eq((await g.state()).phase, 'playing', 'phase after Escape');
    eq(await attr(g, '#pause', 'aria-pressed'), 'false', '#pause aria-pressed after resuming');
    await g.page.keyboard.press('KeyP');
    await g.page.keyboard.press('KeyP');
    eq((await g.state()).phase, 'playing', 'phase after KeyP twice');
  } },
  { id: 'AC-6.4', cls: 'audio', title: 'mute toggle persists', async run(t) {
    const g = await t.open();
    await g.reset();
    const m0 = (await g.state()).audio.muted;
    eq(m0, false, 'audio.muted on a fresh profile');
    await g.page.keyboard.press('KeyM');
    eq((await g.state()).audio.muted, true, 'audio.muted after KeyM');
    eq(await attr(g, '#mute', 'aria-pressed'), 'true', '#mute aria-pressed after KeyM');
    eq(await g.page.evaluate(() => localStorage.getItem('sparkrun.muted')), '1', "localStorage['sparkrun.muted']");
    await g.reload();
    eq((await g.state()).audio.muted, true, 'audio.muted after reload');
    await g.page.keyboard.press('KeyM');
    eq((await g.state()).audio.muted, false, 'audio.muted after KeyM again');
    eq(await g.page.evaluate(() => localStorage.getItem('sparkrun.muted')), '0', "localStorage['sparkrun.muted'] after unmuting");
    for (const [label, target, how] of [['desktop', g, 'click'], ['phone', await t.open({ context: PHONE }), 'tap']]) {
      const setting = async (muted, action) => {
        eq((await target.state()).audio.muted, muted, `${label} audio.muted ${action}`);
        eq(await attr(target, '#mute', 'aria-pressed'), String(muted), `${label} #mute aria-pressed ${action}`);
        eq(await target.page.evaluate(() => localStorage.getItem('sparkrun.muted')), muted ? '1' : '0', `${label} persisted mute ${action}`);
      };
      eq((await target.state()).audio.muted, false, `${label} starts the button check unmuted`);
      await press(target, '#mute', how);
      await setting(true, `after ${how}`);
      await target.reload();
      await setting(true, 'after reload');
      await press(target, '#mute', how);
      await setting(false, `after the second ${how}`);
    }
  } },
  { id: 'AC-6.5', cls: 'audio', title: 'sound names and native audio output after a gesture', async run(t) {
    const g = await t.open({ init: installAudioProbe });
    // Audio must be unlocked by real browser input. Debug setup and step calls
    // remain useful for arranging each event, but cannot supply that gesture.
    await g.reset({ phase: 'title' });
    await g.page.keyboard.press('Enter');
    await g.reset({ phase: 'playing' });
    await g.dbg('setPlayer', 20, 4, 'left');
    let before = await beginAudioObservation(g);
    eq((await g.step(2)).audio.lastSfx, 'bit', 'lastSfx after eating a bit');
    await assertSynthesizedAudio(g, before, 'bit');
    for (const n of NAMES) await g.dbg('setDrone', n, { tileX: 25, tileY: 27, dir: 'left', state: 'active' });
    await g.dbg('setPlayer', 1, 2, 'left');
    before = await beginAudioObservation(g);
    eq((await g.step(1)).audio.lastSfx, 'core', 'lastSfx after eating a core');
    await assertSynthesizedAudio(g, before, 'core');
    await g.dbg('setDrone', 'hunter', { tileX: 1, tileY: 2 });
    before = await beginAudioObservation(g);
    eq((await g.step(1)).audio.lastSfx, 'droneEaten', 'lastSfx after catching a drone');
    await assertSynthesizedAudio(g, before, 'droneEaten');
    before = await beginAudioObservation(g);
    await g.dbg('kill');
    eq((await g.step(1)).audio.lastSfx, 'death', 'lastSfx after dying');
    await assertSynthesizedAudio(g, before, 'death');
  } },
  { id: 'AC-6.6', cls: 'audio', title: 'works without Web Audio', async run(t) {
    const g = await t.open({ init: () => { delete window.AudioContext; delete window.webkitAudioContext; window.AudioContext = undefined; window.webkitAudioContext = undefined; } });
    await g.reset({ phase: 'playing' });
    await g.page.keyboard.press('KeyM');
    await g.page.keyboard.press('KeyM');
    await g.dbg('setPlayer', 20, 4, 'left');
    const s = await g.step(120);
    eq(s.audio.available, false, 'audio.available without Web Audio');
    assert(s.score > 0, 'game should still be playable (score > 0 after moving along row 4)');
    assert(!g.errors.length, 'errors without Web Audio: ' + g.errors.slice(0, 2).join(' | '));
  } },
  { id: 'AC-6.7', cls: 'persistence', title: 'high score persists', async run(t) {
    const g = await t.open();
    await g.reset({ phase: 'playing', lives: 1, score: 5000 });
    await g.dbg('kill');
    const s = await g.step(95);
    eq(s.phase, 'gameOver', 'phase after losing the only life');
    eq(await g.page.evaluate(() => localStorage.getItem('sparkrun.highScore')), '5000', "localStorage['sparkrun.highScore']");
    await g.reload();
    await g.reset();
    const r = await g.step(1);
    eq(r.highScore, 5000, 'highScore after reload');
    eq((await g.page.evaluate(() => document.querySelector('#high-score')?.textContent || '')).trim(), '5000', '#high-score text after reload');

    // Exercise ordinary collection, including a new record before gameOver.
    // Debug score setters may update highScore themselves and mask this path.
    for (const score of [0, 5000]) {
      await g.playing({ score }, { invulnerable: true, freezeDrones: true });
      await g.dbg('setPlayer', 20, 4, 'left');
      const before = await g.state();
      const after = await g.step(2);
      eq(after.phase, 'playing', 'phase during live high-score collection');
      assert(after.score > before.score && after.bitsRemaining < before.bitsRemaining,
        'live high-score probe requires ordinary bit collection (score increase and bit removal)');
      const expected = Math.max(5000, after.score);
      eq(after.highScore, expected, 'highScore immediately after ordinary bit collection from score ' + score);
      eq((await g.page.evaluate(() => document.querySelector('#high-score')?.textContent || '')).trim(),
        String(expected), '#high-score immediately after ordinary bit collection from score ' + score);
    }
  } },
  { id: 'AC-6.8', cls: 'dom', title: 'game over to title to new game', async run(t) {
    const g = await t.open();
    await g.reset({ phase: 'playing', lives: 1, score: 300 });
    await g.dbg('kill');
    await g.step(95);
    eq((await g.state()).phase, 'gameOver', 'phase');
    await g.page.keyboard.press('Enter');
    let s = await g.step(1);
    eq(s.phase, 'title', 'phase after Enter in gameOver');
    await g.page.keyboard.press('Enter');
    s = await g.step(1);
    eq([s.phase, s.score, s.lives, s.level], ['ready', 0, 3, 1], '[phase,score,lives,level] after Enter on the title');
  } },
  { id: 'AC-6.9', cls: 'a11y', title: 'announcer', async run(t) {
    const g = await t.open();
    await g.reset({ phase: 'title' });
    await g.page.keyboard.press('Enter');
    await g.step(1);
    assert((await announcer(g)).includes('ready'), `#announcer should say Ready, got ${JSON.stringify(await announcer(g))}`);
    await g.step(125);
    await g.page.keyboard.press('KeyP');
    assert((await announcer(g)).includes('paused'), `#announcer should say Paused, got ${JSON.stringify(await announcer(g))}`);
    await g.page.keyboard.press('KeyP');
    await g.reset({ phase: 'playing', lives: 1 });
    await g.dbg('kill');
    await g.step(95);
    assert((await announcer(g)).includes('game over'), `#announcer should say Game over, got ${JSON.stringify(await announcer(g))}`);
  } },
  { id: 'AC-6.10', cls: 'a11y', title: 'reduced motion', async run(t) {
    const g = await t.open({ context: { reducedMotion: 'reduce' } });
    const s = await g.reset();
    eq(s.reducedMotion, true, 'reducedMotion with prefers-reduced-motion: reduce');
    const h = await t.open();
    eq((await h.reset()).reducedMotion, false, 'reducedMotion without the preference');
  } },
  { id: 'AC-6.11', cls: 'input', title: 'touch d-pad and swipe', async run(t) {
    const g = await t.open({ context: { hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } } });
    await g.playing({}, { invulnerable: true, freezeDrones: true });
    const vis = await g.page.evaluate(() => { const d = document.querySelector('#dpad'); if (!d) return false; const r = d.getBoundingClientRect(); const cs = getComputedStyle(d); return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 0 && r.height > 0; });
    assert(vis, '#dpad should be visible on a touch device');
    await g.dbg('setPlayer', 20, 4, 'left'); await g.input(null);
    await g.page.tap('#dpad button[data-dir="up"]');
    let s = await g.state();
    assert(s.player.nextDir === 'up' || s.player.dir === 'up', `tapping the up button should set nextDir up; got nextDir=${s.player.nextDir}`);
    await g.dbg('setPlayer', 20, 4, 'left'); await g.input(null);
    const box = await g.page.locator('#game').boundingBox();
    const cdp = await g.ctx.newCDPSession(g.page);
    const cx = box.x + box.width / 2, cy = box.y + box.height / 2;
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: cx, y: cy }] });
    for (let i = 1; i <= 4; i++) await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: cx + i, y: cy + i * 15 }] });
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    s = await g.state();
    assert(s.player.nextDir === 'down' || s.player.dir === 'down', `a 60 px downward swipe on the canvas should set nextDir down; got nextDir=${s.player.nextDir}`);
  } },
  { id: 'AC-6.12', cls: 'dom', title: 'responsive canvas', async run(t) {
    for (const vp of [{ width: 390, height: 844 }, { width: 1440, height: 900 }]) {
      const g = await t.open({ context: { viewport: vp, deviceScaleFactor: 2 } });
      await g.reset();
      await g.page.waitForTimeout(300);
      const m = await g.page.evaluate(() => {
        const c = document.querySelector('#game'), r = c.getBoundingClientRect();
        return { l: r.left, t: r.top, r: r.right, b: r.bottom, w: r.width, h: r.height, bw: c.width, bh: c.height, sw: document.documentElement.scrollWidth, cw: document.documentElement.clientWidth };
      });
      const where = `${vp.width}x${vp.height}`;
      assert(m.w > 100 && m.l >= -1 && m.t >= -1 && m.r <= vp.width + 1 && m.b <= vp.height + 1, `${where}: canvas must lie inside the viewport, got ${JSON.stringify(m)}`);
      assert(m.sw <= m.cw + 1, `${where}: horizontal scroll (scrollWidth ${m.sw} > clientWidth ${m.cw})`);
      assert(Math.abs(m.bw - m.w * 2) <= 3 && Math.abs(m.bh - m.h * 2) <= 3, `${where}: backing store ${m.bw}x${m.bh} should be about 2x the CSS size ${m.w.toFixed(1)}x${m.h.toFixed(1)}`);
    }
  } },
  { id: 'AC-6.13', cls: 'quality', title: 'performance', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    const ms = await g.page.evaluate(() => { const t0 = performance.now(); window.SparkRun.step(3600); return performance.now() - t0; });
    assert(ms < 1500, `step(3600) took ${ms.toFixed(0)} ms (limit 1500 ms)`);
  } },
  { id: 'AC-6.14', cls: 'quality', title: 'soak test with invariants', async run(t) {
    const g = await t.open();
    await g.playing({ seed: 11 }, { invulnerable: true });
    const bad = await g.loop(20000, `
      if (i % 12 === 0) S.input(['up','left','down','right'][((i / 12) * 2654435761 >>> 0) % 4]);
      if (i % 2500 === 2000) S.debug.eatBits(240);
      const s = S.step(1);
      if (i === 19999) out.push({ final: true, level: s.level, phase: s.phase });
      const tiles = s.maze.tiles, ch = (x, y) => (tiles[y] || '')[x];
      const n = tiles.join('').split('').filter(c => c === '.' || c === 'o').length;
      const v = [];
      if (n !== s.bitsRemaining) v.push('bitsRemaining ' + s.bitsRemaining + ' vs ' + n);
      const p = s.player, pc = ch(p.tileX, p.tileY);
      if (!(pc === '.' || pc === 'o' || pc === ' ')) v.push('Spark on ' + JSON.stringify(pc) + ' at ' + p.tileX + ',' + p.tileY);
      for (const e of [p, ...s.drones]) if (!(e.x >= -0.5 && e.x < 27 && e.y >= 0 && e.y <= 28)) v.push('position out of range ' + e.x + ',' + e.y);
      for (const d of s.drones) {
        const c = ch(d.tileX, d.tileY);
        const corridor = c === '.' || c === 'o' || c === ' ';
        const free = ['active','frightened','returning'].includes(d.state);
        const gate = ['docked','leaving','entering'].includes(d.state);
        if (!(free && corridor || gate && (corridor || c === '-' || c === '='))) v.push(d.name + ' (' + d.state + ') on ' + JSON.stringify(c));
      }
      if (v.length && out.length < 5) out.push({ tick: s.tick, level: s.level, v });`);
    const fin = bad.find(x => x.final); bad.splice(bad.indexOf(fin), fin ? 1 : 0);
    assert(!bad.length, 'invariant violations: ' + JSON.stringify(bad));
    assert(fin && fin.level >= 4, `the soak run should pass through several levels, reached level ${fin && fin.level}`);
    assert(!g.errors.length, 'errors during soak: ' + g.errors.slice(0, 2).join(' | '));
  } },
  { id: 'AC-6.15', cls: 'input', title: 'on-screen start and continue buttons', async run(t) {
    const g = await t.open();
    await g.reset({ phase: 'title' }); await g.page.waitForTimeout(150);
    let b = await control(g, '#start-classic', { phase: 'title', name: /Play/i });
    assert(b.inOverlay, '#start-classic must be inside #overlay');
    await press(g, '#start-classic');
    let s = await g.state();
    eq([s.phase, s.score, s.lives, s.level], ['ready', 0, 3, 1], '[phase, score, lives, level] after clicking #start-classic on the title');
    await g.page.waitForTimeout(150);
    assert(!(await shown(g, '#start-classic')), '#start-classic must be hidden in phase ready');
    s = await g.step(125); eq(s.phase, 'playing', 'phase 125 ticks after the start'); await g.page.waitForTimeout(150);
    assert(!(await shown(g, '#start-classic')), '#start-classic must be hidden in phase playing');
    const c0 = await ui(g, '#continue'); assert(c0, '#continue: no element with this id in the page');
    assert(!c0.visible, '#continue must be hidden in phase playing');
    await g.reset({ phase: 'playing', lives: 1, score: 300 }); await g.dbg('kill'); s = await g.step(95);
    eq(s.phase, 'gameOver', 'phase 95 ticks after losing the last life'); await g.page.waitForTimeout(150);
    const c = await control(g, '#continue', { phase: 'gameOver' });
    assert(c.inOverlay, '#continue must be inside #overlay');
    assert(!(await shown(g, '#start-classic')), '#start-classic must be hidden in phase gameOver');
    await press(g, '#continue');
    eq((await g.state()).phase, 'title', 'phase after clicking #continue in gameOver');
    await g.page.keyboard.press('Enter');
    eq((await g.state()).phase, 'ready', 'phase after Enter on the title: the keyboard must keep working');
  } },
  { id: 'AC-6.16', cls: 'input', title: 'a whole game by touch on a phone', async run(t) {
    const g = await t.open({ context: PHONE });
    await g.reset({ phase: 'title' }); await g.page.waitForTimeout(200);
    inViewport(await control(g, '#start-classic', { phase: 'title', name: /Play/i }), '#start-classic');
    await press(g, '#start-classic', 'tap');
    let s = await g.state(); eq(s.phase, 'ready', 'phase after tapping #start-classic');
    s = await g.step(125); eq(s.phase, 'playing', 'phase 125 ticks after the start'); await g.page.waitForTimeout(150);
    await g.dbg('setFlags', { invulnerable: true, freezeDrones: true });
    await assertTouchDirections(g);
    inViewport(await control(g, '#pause', { phase: 'playing', min: 0 }), '#pause');
    await press(g, '#pause', 'tap'); eq((await g.state()).phase, 'paused', 'phase after tapping #pause while playing');
    await press(g, '#pause', 'tap'); eq((await g.state()).phase, 'playing', 'phase after tapping #pause again');
    await g.reset({ phase: 'playing', lives: 1 }); await g.dbg('kill'); s = await g.step(95);
    eq(s.phase, 'gameOver', 'phase 95 ticks after losing the last life'); await g.page.waitForTimeout(150);
    inViewport(await control(g, '#continue', { phase: 'gameOver' }), '#continue');
    await press(g, '#continue', 'tap');
    eq((await g.state()).phase, 'title', 'phase after tapping #continue in gameOver');
  } },
];
