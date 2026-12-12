import { assert, eq, near, drone, NAMES, OPP, tileAt, inTunnel, PARK } from './lib.mjs';

const FREEZE = { invulnerable: true, freezeDrones: true };
const T = d => d.target && [d.target.x, d.target.y];
const RANDOM_WALK = `if (i % 23 === 0) S.input(['up','left','down','right'][(i * 7 + 1) % 4]);`;

export default [
  { id: 'AC-3.1', cls: 'ai', title: 'hunter chase target', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setMode', 'chase');
    for (const [x, y, d] of [[3, 19, 'left'], [21, 1, 'up'], [13, 27, 'right']]) {
      await g.dbg('setPlayer', x, y, d);
      const s = await g.step(1);
      eq(T(drone(s, 'hunter')), [s.player.tileX, s.player.tileY], `hunter target with Spark on (${s.player.tileX},${s.player.tileY})`);
    }
  } },
  { id: 'AC-3.2', cls: 'ai', title: 'scout chase target', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setMode', 'chase');
    await g.dbg('setDrone', 'scout', { tileX: 1, tileY: 4, dir: 'up', state: 'active' });
    const exp = { left: [9, 19], right: [17, 19], up: [13, 15], down: [13, 23] };
    for (const d of ['left', 'right', 'up', 'down']) {
      await g.dbg('setPlayer', 13, 19, d);
      const s = await g.step(1);
      eq(T(drone(s, 'scout')), exp[d], `scout target with Spark on (13,19) facing ${d}`);
    }
  } },
  { id: 'AC-3.3', cls: 'ai', title: 'pincer chase target', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setMode', 'chase');
    await g.dbg('setDrone', 'pincer', { tileX: 1, tileY: 1, dir: 'right', state: 'active' });
    for (const [hx, hy, px, py] of [[10, 4, 6, 19], [20, 27, 3, 4]]) {
      await g.dbg('setDrone', 'hunter', { tileX: hx, tileY: hy });
      await g.dbg('setPlayer', px, py, 'left');
      const s = await g.step(1);
      const h = drone(s, 'hunter');
      eq(T(drone(s, 'pincer')), [2 * s.player.tileX - h.tileX, 2 * s.player.tileY - h.tileY], `pincer target (Spark (${s.player.tileX},${s.player.tileY}), hunter (${h.tileX},${h.tileY}))`);
    }
  } },
  { id: 'AC-3.4', cls: 'ai', title: 'drifter chase target', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setMode', 'chase');
    const cases = [[1, 1, 25, 27, 'right', 'far'], [5, 19, 9, 19, 'up', 'near'], [3, 19, 9, 19, 'up', 'exactly 6']];
    for (const [dx, dy, px, py, pd, label] of cases) {
      await g.dbg('setDrone', 'drifter', { tileX: dx, tileY: dy, dir: 'right', state: 'active' });
      await g.dbg('setPlayer', px, py, pd);
      const s = await g.step(1);
      const want = label === 'far' ? [s.player.tileX, s.player.tileY] : [0, 30];
      eq(T(drone(s, 'drifter')), want, `drifter target (${label}: drifter (${dx},${dy}), Spark (${s.player.tileX},${s.player.tileY}))`);
    }
  } },
  { id: 'AC-3.5', cls: 'ai', title: 'scatter corners', async run(t) {
    const g = await t.open();
    await g.playing({}, FREEZE);
    await g.dbg('setMode', 'scatter');
    const spots = { hunter: [1, 1], scout: [25, 1], pincer: [1, 27], drifter: [25, 27] };
    for (const n of NAMES) await g.dbg('setDrone', n, { tileX: spots[n][0], tileY: spots[n][1], dir: 'right', state: 'active' });
    await g.dbg('setPlayer', ...PARK);
    const s = await g.step(1);
    const exp = { hunter: [24, -2], scout: [2, -2], pincer: [26, 30], drifter: [0, 30] };
    for (const n of NAMES) eq(T(drone(s, n)), exp[n], `${n} scatter target`);
  } },
  { id: 'AC-3.6', cls: 'ai', title: 'decision rule at junctions', async run(t) {
    const g = await t.open();
    const cases = [
      { name: 'hunter', at: [5, 4], dir: 'right', spark: [1, 27, 'left'], want: 'down', why: 'target (1,27): down is closest' },
      { name: 'hunter', at: [5, 4], dir: 'down', spark: [5, 1, 'up'], want: 'left', why: 'target (5,1) straight behind: reverse forbidden, left/right tie -> left' },
      { name: 'scout', at: [5, 4], dir: 'left', spark: [4, 7, 'up'], want: 'up', why: 'target (4,3): up/left tie -> up' },
    ];
    for (const c of cases) {
      await g.playing({}, { invulnerable: true });
      await g.dbg('setMode', 'chase');
      await g.dbg('setPlayer', ...c.spark);
      await g.dbg('setDrone', c.name, { tileX: c.at[0], tileY: c.at[1], dir: c.dir, state: 'active' });
      const s = await g.step(3);
      const d = drone(s, c.name);
      eq(d.dir, c.want, `${c.name} leaving (5,4) heading ${c.dir} (${c.why}); position (${d.x.toFixed(2)},${d.y.toFixed(2)})`);
    }
  } },
  { id: 'AC-3.7', cls: 'rules', title: 'no reversals outside mode switches', async run(t) {
    const g = await t.open();
    await g.playing({ seed: 5 }, { invulnerable: true });
    const bad = await g.loop(1500, `${RANDOM_WALK}
      const prev = S.__p || (S.__p = S.getState());
      const s = S.step(1);
      const switched = s.mode !== prev.mode;
      for (let k = 0; k < 4; k++) {
        const a = prev.drones[k], b = s.drones[k];
        const opp = {up:'down',down:'up',left:'right',right:'left'}[a.dir];
        if (a.state === 'active' && b.state === 'active' && b.dir === opp && !switched && out.length < 3) out.push({ tick: s.tick, drone: b.name, from: a.dir, to: b.dir, at: [b.x, b.y] });
      }
      S.__p = s;`);
    assert(!bad.length, 'active drone reversed without a mode switch: ' + JSON.stringify(bad));
  } },
  { id: 'AC-3.8', cls: 'timing', title: 'level 1 mode schedule', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.park();
    // Exercise every finite interval and another 2400 ticks of final chase.
    const tr = await g.loop(6000, 'const s = S.step(1); out.push([s.tick, s.mode, s.modeTicksLeft]);');
    eq(tr[0][1], 'scatter', 'mode on the first playing tick');
    const sw = []; for (let i = 1; i < tr.length; i++) if (tr[i][1] !== tr[i - 1][1]) sw.push([tr[i][0], tr[i][1]]);
    const expected = [[360, 'chase'], [1680, 'scatter'], [2040, 'chase'], [3360, 'scatter'], [3600, 'chase']];
    eq(sw.length, expected.length, 'complete level 1 schedule switch count through 6000 ticks');
    for (let i = 0; i < expected.length; i++) {
      assert(sw[i][1] === expected[i][1] && Math.abs(sw[i][0] - expected[i][0]) <= 1,
        `schedule switch ${i + 1} should be ${expected[i][1]} at tick ${expected[i][0]} ±1, got ${JSON.stringify(sw[i])}`);
    }
    const finalStart = sw.at(-1)[0];
    const dec = tr.every((r, i) => i === 0 || r[0] >= finalStart || r[1] !== tr[i - 1][1] || r[2] === tr[i - 1][2] - 1);
    assert(dec, 'modeTicksLeft does not decrease by 1 throughout every finite playing interval');
    assert(tr.filter(r => r[0] >= finalStart).every(r => r[1] === 'chase' && r[2] === -1),
      'the final chase must remain indefinite with modeTicksLeft=-1');
  } },
  { id: 'AC-3.9', cls: 'rules', title: 'reversal on mode switch', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.park();
    await g.step(340);
    await g.dbg('setFlags', { freezeDrones: true });
    const spots = { hunter: [20, 4, 'left'], scout: [3, 19, 'right'], pincer: [21, 27, 'left'], drifter: [5, 25, 'right'] };
    for (const n of NAMES) await g.dbg('setDrone', n, { tileX: spots[n][0], tileY: spots[n][1], dir: spots[n][2], state: 'active' });
    await g.step(355 - 340);
    await g.dbg('setFlags', { freezeDrones: false });
    const tr = await g.loop(12, 'const s = S.step(1); out.push(s);');
    const k = tr.findIndex((s, i) => i > 0 && s.mode !== tr[i - 1].mode);
    assert(k > 0, 'no mode switch observed between ticks 356 and 367');
    for (let j = 0; j < 4; j++) {
      const a = tr[k - 1].drones[j], b = tr[k].drones[j];
      if (a.state === 'active' && b.state === 'active') eq(b.dir, OPP[a.dir], `${b.name} dir right after the switch (was ${a.dir})`);
    }
  } },
  { id: 'AC-3.10', cls: 'movement', title: 'active drone speed', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.park();
    await g.dbg('setDrone', 'hunter', { tileX: 20, tileY: 4, dir: 'right', state: 'active' });
    const tr = await g.loop(60, 'const d = S.step(1).drones[0]; out.push([d.x, d.y, d.speed, d.tileX, d.tileY, d.state]);');
    let len = 0, px = 20, py = 4;
    for (const [x, y, v, tx, ty, st] of tr) {
      let dx = x - px; if (dx > 13.5) dx -= 27; if (dx < -13.5) dx += 27;
      len += Math.abs(dx) + Math.abs(y - py); px = x; py = y;
      if (st === 'active' && !inTunnel(tx, ty)) near(v, 7.0, 1e-6, `hunter speed on level 1 at (${tx},${ty})`);
    }
    near(len, 7.0, 0.3, 'hunter path length over 60 ticks');
  } },
  { id: 'AC-3.11', cls: 'movement', title: 'tunnel slowdown', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.park();
    await g.dbg('setDrone', 'hunter', { tileX: 4, tileY: 13, dir: 'left', state: 'active' });
    const s = await g.step(1);
    near(drone(s, 'hunter').speed, 3.5, 1e-6, 'hunter speed in the tunnel zone on level 1');
  } },
  { id: 'AC-3.12', cls: 'rules', title: 'level 1 release thresholds', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.park();
    let s = await g.step(5);
    assert(drone(s, 'scout').state !== 'docked', 'scout should leave the dock within 5 playing ticks on level 1');
    s = await g.step(95);
    eq(drone(s, 'pincer').state, 'docked', 'pincer state at tick 100 with bitsEaten 0');
    await g.dbg('eatBits', 29); s = await g.step(2);
    eq(drone(s, 'pincer').state, 'docked', 'pincer state with bitsEaten 29');
    await g.dbg('eatBits', 1); s = await g.step(2);
    assert(drone(s, 'pincer').state !== 'docked', 'pincer should leave within 2 ticks of bitsEaten reaching 30');
    eq(drone(s, 'drifter').state, 'docked', 'drifter state with bitsEaten 30');
    await g.dbg('eatBits', 30); s = await g.step(2);
    assert(drone(s, 'drifter').state !== 'docked', 'drifter should leave within 2 ticks of bitsEaten reaching 60');
  } },
  { id: 'AC-3.13', cls: 'rules', title: 'idle-timer release', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.park();
    const tr = await g.loop(520, 'const s = S.step(1); out.push([s.tick, s.drones[2].state, s.drones[3].state, s.bitsEaten]);');
    eq(tr[tr.length - 1][3], 0, 'bitsEaten (Spark parked on a bit-free tile)');
    const p = tr.find(r => r[1] !== 'docked'), d = tr.find(r => r[2] !== 'docked');
    assert(p && p[0] >= 238 && p[0] <= 244, `pincer should be released by the idle timer about 240 ticks into play, got tick ${p && p[0]}`);
    assert(d && d[0] - p[0] >= 238 && d[0] - p[0] <= 242, `drifter should be released about 240 ticks after the pincer, got ${d ? d[0] - p[0] : 'never'}`);
  } },
  { id: 'AC-3.14', cls: 'rules', title: 'leaving through the gate', async run(t) {
    const g = await t.open();
    const epsilon = 1e-6, leavingStep = 4 / 60, activeSpeed = 7;
    // Release timing is covered separately. Supported placement isolates each
    // drone's specified dock route without waiting for its release threshold.
    for (const [name, startX] of [['scout', 13], ['pincer', 11], ['drifter', 15]]) {
      await g.playing({}, { invulnerable: true });
      await g.park();
      await g.dbg('setDrone', name, { tileX: startX, tileY: 13, dir: 'up', state: 'leaving' });
      const tr = await g.loop(300, `const d = S.step(1).drones.find(d => d.name === '${name}'); out.push([d.x, d.y, d.state, d.dir, d.tileX, d.tileY]);`);
      const firstActive = tr.findIndex(r => r[2] === 'active');
      assert(firstActive >= 0, `${name} never became active within 300 ticks`);
      let previous = [startX, 13], previousProgress = 0;
      for (let i = 0; i <= firstActive; i++) {
        const [x, y, state, dir, tileX, tileY] = tr[i];
        assert(Number.isFinite(x) && Number.isFinite(y), `${name} gate path needs finite actual coordinates`);
        if (state === 'active') {
          // A remaining fraction of this tick can already move the active
          // drone left. Rounded tile coordinates alone cannot prove arrival.
          near(y, 10, epsilon, `${name} must reach actual gate exit y before becoming active`);
          assert(x <= 13 + epsilon && x >= 13 - activeSpeed / 60 - epsilon,
            `${name} active exit x must allow only remaining leftward movement`);
          eq([tileX, tileY, dir], [13, 10, 'left'], `${name} [tileX,tileY,dir] when it becomes active`);
          const remaining = Math.abs(previous[0] - 13) + previous[1] - 10;
          assert(remaining >= -epsilon && remaining / 4 + Math.max(0, 13 - x) / activeSpeed <= 1 / 60 + epsilon,
            `${name} gate transition must fit the remaining leaving/active travel in one tick`);
          break;
        }
        eq(state, 'leaving', `${name} state along its dock exit path`);
        assert(x >= Math.min(startX, 13) - epsilon && x <= Math.max(startX, 13) + epsilon &&
          y >= 10 - epsilon && y <= 13 + epsilon &&
          (Math.abs(y - 13) <= epsilon || Math.abs(x - 13) <= epsilon),
        `${name} must move horizontally to column 13, then vertically through the gate`);
        const progress = Math.abs(x - startX) + 13 - y;
        assert(progress >= previousProgress - epsilon &&
          Math.abs(x - previous[0]) + Math.abs(y - previous[1]) <= leavingStep + epsilon,
        `${name} leaving motion must be continuous at 4 tiles/s`);
        // One tick of tolerance admits start/centre integration conventions,
        // while rejecting stationary or systematically wrong-speed movement.
        near(progress, (i + 1) * leavingStep, leavingStep + epsilon, `${name} actual leaving progress at 4 tiles/s`);
        previous = [x, y]; previousProgress = progress;
      }
    }
  } },
  { id: 'AC-3.15', cls: 'rules', title: 'collision kills Spark', async run(t) {
    const g = await t.open();
    await g.reset({ phase: 'playing' });
    await g.dbg('setPlayer', 20, 4, 'left');
    await g.dbg('setDrone', 'hunter', { tileX: 16, tileY: 4, dir: 'right', state: 'active' });
    let s, n = 0;
    do { s = await g.step(1); n++; } while (s.phase === 'playing' && n < 40);
    eq([s.phase, s.lives], ['dying', 2], '[phase,lives] after the hunter reaches Spark');
    assert(s.events.some(e => e.type === 'death'), 'no "death" event');
    const eaten = s.maze.tiles[4].slice(18, 21);
    s = await g.step(91);
    eq(s.phase, 'ready', 'phase 91 ticks after death');
    eq([s.player.x, s.player.y, s.player.dir], [13, 22, 'left'], 'Spark back at start');
    eq([drone(s, 'hunter').x, drone(s, 'hunter').y, drone(s, 'hunter').state], [13, 10, 'active'], 'hunter back at start');
    eq([drone(s, 'scout').state, drone(s, 'pincer').state, drone(s, 'drifter').state], ['docked', 'docked', 'docked'], 'other drones docked again');
    eq(s.maze.tiles[4].slice(18, 21), eaten, 'bits eaten before the death stay eaten');

    // Supported integer placement followed by actual simulation isolates both
    // arms of the collision rule; no private state or fractional debug props.
    for (const [hunterX, branch] of [[18, 'same tile'], [19, 'distance']]) {
      await g.reset({ phase: 'playing' });
      await g.dbg('setMode', 'chase');
      await g.dbg('setPlayer', 20, 4, 'left');
      await g.dbg('setDrone', 'hunter', { tileX: hunterX, tileY: 4, dir: 'right', state: 'active' });
      const tr = await g.loop(8, "if (S.getState().phase === 'playing') out.push(S.step(1));");
      const hit = tr.find(row => row.phase === 'dying');
      assert(hit, `${branch} contact did not kill Spark`);
      eq(hit.lives, 2, `${branch} contact loses exactly one life`);
      const h = drone(hit, 'hunter');
      const sameTile = hit.player.tileX === h.tileX && hit.player.tileY === h.tileY;
      const distance = Math.hypot(hit.player.x - h.x, hit.player.y - h.y);
      if (branch === 'same tile') {
        assert(sameTile && distance >= 0.6,
          `same-tile collision must be lethal before centres are within 0.6; sameTile=${sameTile}, distance=${distance}`);
      } else {
        assert(!sameTile && distance < 0.6,
          `distance collision must be lethal across a tile boundary; sameTile=${sameTile}, distance=${distance}`);
      }
    }

    await g.reset({ phase: 'playing' });
    await g.dbg('setFlags', { freezeDrones: true });
    await g.dbg('setPlayer', 20, 4, 'left');
    for (const name of ['hunter', 'scout']) {
      await g.dbg('setDrone', name, { tileX: 20, tileY: 4, dir: 'right', state: 'active' });
    }
    s = await g.step(1);
    eq([s.phase, s.lives], ['dying', 2], 'overlapping active drones cause one life loss');
    eq(s.events.filter(e => e.type === 'death').length, 1, 'overlapping contacts emit one death event');
    s = await g.step(1);
    eq([s.phase, s.lives], ['dying', 2], 'dying does not repeat the collision loss');
    eq(s.events.filter(e => e.type === 'death').length, 1, 'dying does not repeat the death event');
  } },
  { id: 'AC-3.16', cls: 'rules', title: 'game over on last life', async run(t) {
    const g = await t.open();
    await g.reset({ phase: 'playing', lives: 1 });
    await g.dbg('kill');
    let s = await g.step(1);
    eq(s.phase, 'dying', 'phase after debug.kill()');
    s = await g.step(91);
    eq([s.phase, s.lives], ['gameOver', 0], '[phase,lives] 92 ticks after losing the last life');
  } },
  { id: 'AC-3.17', cls: 'rules', title: 'drones stay on walkable tiles', async run(t) {
    const g = await t.open();
    await g.playing({ seed: 9 }, { invulnerable: true });
    const bad = await g.loop(1500, `${RANDOM_WALK}
      const s = S.step(1);
      for (const d of s.drones) {
        const c = s.maze.tiles[d.tileY] && s.maze.tiles[d.tileY][d.tileX];
        const free = ['active','frightened','returning'].includes(d.state);
        if (free && !(c === '.' || c === 'o' || c === ' ') && out.length < 3) out.push({ tick: s.tick, drone: d.name, state: d.state, tile: [d.tileX, d.tileY], char: c });
      }`);
    assert(!bad.length, 'drone on a forbidden tile: ' + JSON.stringify(bad));
  } },
];
