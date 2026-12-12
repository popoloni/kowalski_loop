import { assert, eq, near, MAZE } from './lib.mjs';

const FREEZE = { invulnerable: true, freezeDrones: true };

export default [
  { id: 'AC-2.1', cls: 'movement', title: 'Spark speed on a straight corridor', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setPlayer', 20, 4, 'left');
    const s = await g.step(60);
    near(s.player.x, 12.5, 0.25, 'Spark x after 60 ticks left from (20,4) at 7.5 tiles/s');
    eq(s.player.y, 4, 'Spark y');
  } },
  { id: 'AC-2.2', cls: 'movement', title: 'walls stop Spark', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setPlayer', 1, 4, 'left');
    const s = await g.step(30);
    near(s.player.x, 1, 1e-6, 'Spark x when blocked by the wall at (0,4)');
    eq(s.player.moving, false, 'player.moving when blocked');
  } },
  { id: 'AC-2.3', cls: 'movement', title: 'buffered turn at the next junction', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setPlayer', 8, 4, 'left');
    await g.input('down');
    const s = await g.step(60);
    near(s.player.x, 5, 1e-6, 'Spark x after turning down at column 5 (turns happen exactly on the tile centre)');
    assert(s.player.y > 4, `Spark should have moved down from row 4, y=${s.player.y}`);
    eq(s.player.dir, 'down', 'Spark dir');
  } },
  { id: 'AC-2.4', cls: 'movement', title: 'instant reversal', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setPlayer', 20, 4, 'left');
    const a = await g.step(10);
    await g.input('right');
    const b = await g.step(1);
    eq(b.player.dir, 'right', 'dir one tick after input("right") while moving left between centres');
    assert(b.player.x > a.player.x, `x should increase after reversing (before ${a.player.x}, after ${b.player.x})`);
  } },
  { id: 'AC-2.5', cls: 'movement', title: 'tunnel wrap', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setPlayer', 2, 13, 'left');
    const tr = await g.loop(60, 'const s = S.step(1); out.push([s.player.x, s.player.y, s.player.tileX]);');
    const badTile = tr.find(r => r[2] < 0 || r[2] > 26);
    assert(!badTile, `tileX out of range 0–26: ${JSON.stringify(badTile)}`);
    const last = tr[tr.length - 1];
    assert(last[0] > 20 && last[1] === 13, `after 60 ticks left from (2,13) Spark should have wrapped to x>20 on row 13, got (${last[0]}, ${last[1]})`);
  } },
  { id: 'AC-2.6', cls: 'movement', title: 'Spark never enters the gate', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setPlayer', 13, 10, 'down');
    await g.input('down');
    const tr = await g.loop(30, 'const s = S.step(1); out.push([s.player.x, s.player.y]);');
    assert(tr.every(r => r[1] <= 10 + 1e-9), `Spark moved into the gate: ${JSON.stringify(tr.find(r => r[1] > 10))}`);
  } },
  { id: 'AC-2.7', cls: 'scoring', title: 'bits removed and scored', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setPlayer', 20, 4, 'left');
    const tr = await g.loop(40, 'const s = S.step(1); out.push({ x: s.player.tileX, y: s.player.tileY, score: s.score, rem: s.bitsRemaining, eaten: s.bitsEaten, row: s.maze.tiles[4] });', '');
    const s0 = { score: 0, rem: 233, eaten: 0 };
    let prev = s0;
    for (const r of tr) {
      eq(r.row[r.x], ' ', `tile (${r.x},4) after Spark stood on it`);
      const gone = prev.rem - r.rem;
      eq(r.score - prev.score, 10 * gone, `score change for ${gone} bit(s) eaten at tile (${r.x},4)`);
      eq(r.eaten - prev.eaten, gone, 'bitsEaten change');
      prev = r;
    }
    assert(prev.rem < 233 - 3, 'Spark should have eaten several bits moving left along row 4');
  } },
  { id: 'AC-2.8', cls: 'scoring', title: 'core scores 50', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setPlayer', 1, 2, 'left');
    const s = await g.step(1);
    eq(s.score, 50, 'score after eating the core at (1,2)');
    eq(s.maze.tiles[2][1], ' ', 'core tile after eating');
    eq(s.bitsRemaining, 232, 'bitsRemaining');
    assert(s.events.some(e => e.type === 'core'), 'no "core" event logged');
  } },
  { id: 'AC-2.9', cls: 'scoring', title: 'bitsRemaining invariant', async run(t) {
    const g = await t.open();
    await g.playing({ seed: 3 }, { invulnerable: true });
    const bad = await g.loop(600, `
      if (i % 20 === 0) S.input(['up','left','down','right'][(i / 20 * 7 + 3) % 4]);
      const s = S.step(1);
      const n = s.maze.tiles.join('').split('').filter(c => c === '.' || c === 'o').length;
      if (n !== s.bitsRemaining && out.length < 3) out.push({ tick: s.tick, counted: n, reported: s.bitsRemaining });`);
    assert(!bad.length, 'bitsRemaining differs from the collectibles in maze.tiles: ' + JSON.stringify(bad));
  } },
  { id: 'AC-2.10', cls: 'rules', title: 'level completion', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('eatBits', 232);
    let s = await g.state();
    eq(s.bitsRemaining, 1, 'bitsRemaining after debug.eatBits(232)');
    await g.dbg('setPlayer', 23, 27, 'right');
    const before = (await g.state()).tick;
    let n = 0;
    while (s.phase !== 'levelComplete' && n < 60) { s = await g.step(1); n++; }
    eq(s.phase, 'levelComplete', 'phase after eating the last collectible at (25,27)');
    eq(s.tick, before + n, 'global tick must not reset when entering levelComplete');
    const score = s.score;
    const completedAt = s.tick;
    eq((await g.step(119)).phase, 'levelComplete', 'phase 119 ticks into levelComplete');
    s = await g.step(1);
    eq([s.level, s.phase, s.bitsRemaining, s.score, s.lives], [2, 'ready', 233, score, 3], '[level,phase,bitsRemaining,score,lives] 120 ticks after completion');
    eq(s.tick, completedAt + 120, 'global tick must continue across the next-level reset');
    eq((await g.step(119)).phase, 'ready', 'next level ready lasts 119 ticks');
    s = await g.step(1);
    eq(s.phase, 'playing', 'next level starts after 120 ready ticks');
    eq(s.tick, completedAt + 240, 'global tick continues across levelComplete and ready');
  } },
  { id: 'AC-2.11', cls: 'timing', title: 'determinism', async run(t) {
    const script = `
      S.reset({ seed: 42, phase: 'playing' });
      const plan = [[0,'up'],[90,'left'],[200,'down'],[330,'right'],[480,'up'],[640,'left'],[800,'down'],[950,'right'],[1100,'up']];
      for (let i = 0; i < 1200; i++) { const p = plan.find(x => x[0] === i); if (p) S.input(p[1]); S.step(1); }
      return JSON.stringify(S.getState());`;
    const run = async () => { const g = await t.open(); return g.page.evaluate(src => (new Function('S', src))(window.SparkRun), script); };
    const a = await run(), b = await run();
    assert(a === b, 'two runs with the same seed and inputs produced different getState() after 1200 ticks');
  } },
  { id: 'AC-2.12', cls: 'movement', title: 'Spark speed per level', async run(t) {
    const g = await t.open();
    for (const [level, v] of [[1, 7.5], [2, 8.5], [5, 9.0]]) {
      await g.playing({ level }, FREEZE);
      await g.dbg('setPlayer', 20, 4, 'left');
      const s = await g.step(3);
      near(s.player.speed, v, 1e-6, `player.speed on level ${level}`);
    }
  } },
];
