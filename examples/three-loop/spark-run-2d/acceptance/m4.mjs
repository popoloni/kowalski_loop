import { assert, eq, near, drone, NAMES, OPP, inTunnel, PARK } from './lib.mjs';

const CORE = [1, 2, 'left']; // standing on the core at (1,2); moving left is blocked
const FAR = { hunter: [25, 27, 'left'], scout: [1, 27, 'right'], pincer: [25, 19, 'left'], drifter: [1, 19, 'right'] };

async function allActive(g) {
  for (const n of NAMES) await g.dbg('setDrone', n, { tileX: FAR[n][0], tileY: FAR[n][1], dir: FAR[n][2], state: 'active' });
}

function checkCountdown(trace, duration, label) {
  const first = trace[0].overload.ticksLeft;
  assert([duration, duration - 1].includes(first), `${label} should start at ${duration} ticks (or one less after activation), got ${first}`);
  for (const [i, s] of trace.entries()) {
    const expected = Math.max(0, first - i);
    eq(s.overload.ticksLeft, expected, `${label} countdown at tick ${i} must decrease once per playing tick`);
    eq(s.overload.active, expected > 0, `${label} active at tick ${i}`);
  }
}

// Manhattan travel admits turns at tile centres; only the real tunnel wraps.
function travel(a, b) {
  assert([a.x, a.y, b.x, b.y].every(Number.isFinite), 'drone movement must expose finite positions');
  let dx = Math.abs(b.x - a.x);
  if (Math.abs(a.y - 13) < 1e-6 && Math.abs(b.y - 13) < 1e-6) dx = Math.min(dx, Math.abs(27 - dx));
  return dx + Math.abs(b.y - a.y);
}

export default [
  { id: 'AC-4.1', cls: 'rules', title: 'core starts overload', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.park();
    await g.dbg('setDrone', 'hunter', { tileX: 20, tileY: 4, dir: 'left', state: 'active' });
    const a = await g.step(4);
    eq(drone(a, 'hunter').dir, 'left', 'hunter dir before the core');
    await g.dbg('setPlayer', ...CORE);
    const s = await g.step(1);
    assert(s.overload.active, 'overload.active should be true after eating a core');
    assert([419, 420].includes(s.overload.ticksLeft), `overload.ticksLeft on level 1 should be 420 (or 419 after the same tick), got ${s.overload.ticksLeft}`);
    eq([drone(s, 'hunter').state, drone(s, 'hunter').dir], ['frightened', 'right'], 'hunter [state,dir] after the core (must reverse)');
  } },
  { id: 'AC-4.2', cls: 'movement', title: 'frightened and overload speeds', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.dbg('setDrone', 'hunter', { tileX: 20, tileY: 27, dir: 'left', state: 'active' });
    await g.dbg('setPlayer', ...CORE);
    await g.step(1);
    await g.dbg('setPlayer', 20, 4, 'left');
    const s = await g.step(3);
    const h = drone(s, 'hunter');
    eq([h.state, h.target], ['frightened', null], 'hunter [state,target] during overload');
    if (!inTunnel(h.tileX, h.tileY)) near(h.speed, 4.5, 1e-6, 'frightened drone speed on level 1');
    near(s.player.speed, 8.0, 1e-6, 'Spark speed during overload on level 1');
  } },
  { id: 'AC-4.3', cls: 'ai', title: 'frightened movement deterministic', async run(t) {
    const run = async () => {
      const g = await t.open();
      await g.playing({ seed: 7 }, { invulnerable: true });
      await allActive(g);
      // The first second is away from Spark and the tunnel, so its travel
      // measures frightened speed without imposing any particular random turn.
      await g.dbg('setDrone', 'hunter', { tileX: 20, tileY: 4, dir: 'left', state: 'active' });
      await g.dbg('setPlayer', ...CORE);
      const start = await g.step(1);
      const trace = [start.drones, ...await g.loop(300, 'out.push(S.step(1).drones);')];
      // The same free-state walkability rule as AC3.17 applies during overload.
      // Collecting a bit/core only changes one walkable character to another.
      for (const [i, drones] of trace.entries()) for (const d of drones) {
        if (!['active', 'frightened', 'returning'].includes(d.state)) continue;
        const c = start.maze.tiles[d.tileY]?.[d.tileX];
        assert(['.', 'o', ' '].includes(c),
          `${d.name} on a forbidden tile during frightened trace at sample ${i}: state=${d.state}, tile=[${d.tileX},${d.tileY}], char=${JSON.stringify(c)}`);
      }
      let distance = 0;
      for (let i = 1; i <= 60; i++) {
        const a = drone({ drones: trace[i - 1] }, 'hunter'), b = drone({ drones: trace[i] }, 'hunter');
        eq([a.state, b.state], ['frightened', 'frightened'], 'hunter must remain frightened during the first second');
        distance += travel(a, b);
      }
      near(distance, 4.5, 0.3, 'actual frightened travel in one second');
      return trace;
    };
    const a = await run(), b = await run();
    assert(JSON.stringify(a) === JSON.stringify(b), 'frightened drone trajectories must agree throughout two runs with the same seed');
  } },
  { id: 'AC-4.4', cls: 'timing', title: 'flashing in the last 120 ticks', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.dbg('setPlayer', ...CORE);
    const bad = await g.loop(430, `const s = S.step(1); const o = s.overload;
      if (o.active && o.flashing !== (o.ticksLeft <= 120) && out.length < 3) out.push({ ticksLeft: o.ticksLeft, flashing: o.flashing });`);
    assert(!bad.length, 'overload.flashing should be true exactly while ticksLeft <= 120: ' + JSON.stringify(bad));
  } },
  { id: 'AC-4.5', cls: 'rules', title: 'overload ends and pauses the mode schedule', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.park();
    await allActive(g);
    const before = await g.step(20);
    await g.dbg('setPlayer', ...CORE);
    const tr = await g.loop(440, 'const s = S.step(1); out.push(s);');
    checkCountdown(tr, 420, 'level 1 overload');
    const end = tr.findIndex((s, i) => i > 0 && tr[i - 1].overload.active && !s.overload.active);
    assert(end > 0, 'overload did not end within 440 ticks');
    const prev = tr[end - 1], s = tr[end];
    for (let k = 0; k < 4; k++) if (prev.drones[k].state === 'frightened') eq(s.drones[k].state, 'active', `${s.drones[k].name} state when the overload ends`);
    assert(!s.drones.some(d => d.state === 'frightened'), 'a drone is still frightened after the overload ended');
    assert(Math.abs(s.modeTicksLeft - before.modeTicksLeft) <= 2, `modeTicksLeft advanced during overload: ${before.modeTicksLeft} before, ${s.modeTicksLeft} after`);
  } },
  { id: 'AC-4.6', cls: 'scoring', title: 'chain scoring and returning', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await allActive(g);
    await g.dbg('setPlayer', ...CORE);
    let s = await g.step(1);
    for (const n of NAMES) eq(drone(s, n).state, 'frightened', `${n} state after the core`);
    let score = s.score;
    const vals = [150, 300, 600, 1200];
    for (let i = 0; i < 4; i++) {
      await g.dbg('setDrone', NAMES[i], { tileX: 1, tileY: 2 });
      s = await g.step(1);
      eq(s.score - score, vals[i], `points for catching drone #${i + 1} (${NAMES[i]})`);
      score = s.score;
      const d = drone(s, NAMES[i]);
      eq([d.state, d.target && [d.target.x, d.target.y]], ['returning', [13, 10]], `${NAMES[i]} [state,target] after being caught`);
    }
    s = await g.step(1);
    near(drone(s, 'drifter').speed, 14, 1e-6, 'returning drone speed');
  } },
  { id: 'AC-4.7', cls: 'rules', title: 'returning drone re-enters and leaves', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await allActive(g);
    await g.dbg('setPlayer', ...CORE);
    await g.step(1);
    await g.dbg('setDrone', 'hunter', { tileX: 1, tileY: 2 });
    const trace = await g.loop(900, "out.push(S.step(1).drones.find(d => d.name === 'hunter'));");
    eq(trace[0].state, 'returning', 'hunter state immediately after being caught');
    assert([trace[0].x, trace[0].y].every(Number.isFinite), 'returning hunter must expose finite positions');
    near(trace[0].x, 1, 0.3, 'caught hunter starts its return at the collision x');
    near(trace[0].y, 2, 0.3, 'caught hunter starts its return at the collision y');
    const want = ['returning', 'entering', 'leaving', 'active'];
    let k = 0;
    for (let i = 1; i < trace.length && k < 3; i++) {
      const a = trace[i - 1], b = trace[i];
      // The fastest lifecycle state travels 14/60 tiles per tick. Allow a
      // small centre snap, but reject teleporting to a lifecycle waypoint.
      assert(travel(a, b) <= 14 / 60 + 0.1, 'returning lifecycle must move continuously through the maze and gate');
      if (b.state !== a.state) {
        eq(b.state, want[k + 1], 'hunter returning lifecycle state order');
        k++;
        const y = k === 2 ? 13 : 10;
        near(b.x, 13, 0.3, `${b.state} transition must occur at gate/dock x`);
        near(b.y, y, 0.3, `${b.state} transition must occur at gate/dock y`);
      }
      if (b.state === 'entering' || b.state === 'leaving') {
        near(b.x, 13, 0.3, 'entering/leaving hunter must traverse the gate column');
        assert(b.y >= 9.7 && b.y <= 13.3, 'entering/leaving hunter must stay on the gate-to-dock route');
      }
    }
    assert(k === 3, 'hunter must travel returning → entering → leaving → active within 15 s');
  } },
  { id: 'AC-4.8', cls: 'rules', title: 'frightened and returning drones are harmless', async run(t) {
    const g = await t.open();
    await g.reset({ phase: 'playing' });
    await allActive(g);
    await g.dbg('setPlayer', ...CORE);
    await g.step(1);
    await g.dbg('setDrone', 'scout', { tileX: 1, tileY: 2 });
    let s = await g.step(1);
    eq([s.phase, s.lives, drone(s, 'scout').state], ['playing', 3, 'returning'], '[phase,lives,scout] after touching a frightened drone');
    await g.dbg('setDrone', 'scout', { tileX: 1, tileY: 2 });
    s = await g.step(1);
    eq([s.phase, s.lives], ['playing', 3], '[phase,lives] after touching a returning drone');
  } },
  { id: 'AC-4.9', cls: 'scoring', title: 'second core restarts overload and chain', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await allActive(g);
    await g.dbg('setPlayer', ...CORE);
    await g.step(30);
    await g.dbg('setDrone', 'hunter', { tileX: 1, tileY: 2 });
    let s = await g.step(1);
    eq(s.overload.chainIndex, 1, 'chainIndex after one catch');
    await g.dbg('setPlayer', 25, 2, 'right');
    s = await g.step(1);
    assert([419, 420].includes(s.overload.ticksLeft), `ticksLeft after a second core should restart at 420, got ${s.overload.ticksLeft}`);
    eq(s.overload.chainIndex, 0, 'chainIndex after a second core');
    const score = s.score;
    const victim = s.drones.find(d => d.state === 'frightened');
    assert(victim, 'no frightened drone after the second core');
    await g.dbg('setDrone', victim.name, { tileX: 25, tileY: 2 });
    s = await g.step(1);
    eq(s.score - score, 150, 'first catch after the second core');
  } },
  { id: 'AC-4.10', cls: 'timing', title: 'overload duration per level', async run(t) {
    const g = await t.open();
    for (const [level, d] of [[2, 360], [3, 300], [4, 240], [5, 180], [6, 120], [8, 120], [9, 60], [12, 60]]) {
      await g.playing({ level }, { invulnerable: true });
      await g.dbg('setPlayer', ...CORE);
      const s = await g.step(1);
      const trace = [s, ...await g.loop(d + 1, 'out.push(S.step(1));')];
      checkCountdown(trace, d, `level ${level} overload`);
    }
  } },
  { id: 'AC-4.11', cls: 'rules', title: 'docked drones unaffected', async run(t) {
    const g = await t.open();
    await g.playing({}, { invulnerable: true });
    await g.dbg('setPlayer', ...CORE);
    const s = await g.step(1);
    eq([drone(s, 'pincer').state, drone(s, 'drifter').state], ['docked', 'docked'], '[pincer,drifter] state when an overload starts while they are docked');
  } },
];
