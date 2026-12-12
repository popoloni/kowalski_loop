// Verifier-only fixtures. No product implementation and no model calls.
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { TESTS, captureDiagnostics, main, selectMilestones } from './run.mjs';
import { PALETTE, summarizePixels } from './visual.mjs';
import { Fail, makeHarness, MAZE } from './lib.mjs';
import M3_TESTS from './m3.mjs';
import M4_TESTS from './m4.mjs';

const m3Criterion = id => M3_TESTS.find(row => row.id === id);
const m4Criterion = id => M4_TESTS.find(row => row.id === id);

function modeTrace({ thirdScatter = 240, finiteFinal = false, badCountdown = false } = {}) {
  const switches = [360, 1680, 2040, 3360, 3360 + thirdScatter];
  return Array.from({ length: 6000 }, (_, index) => {
    const tick = index + 1, interval = switches.filter(boundary => tick >= boundary).length;
    const mode = interval % 2 ? 'chase' : 'scatter';
    const left = interval < switches.length ? switches[interval] - tick : -1;
    return [tick, mode, interval === 5 && finiteFinal ? 6000 - tick :
      (badCountdown && interval === 3 ? left * 2 : left)];
  });
}
function scheduleHarness(trace) {
  return { async open() { return {
    async playing() {}, async park() {},
    async loop(n) { assert.equal(n, 6000); return trace; },
  }; } };
}

test('AC3.8 accepts every specified level-one interval and indefinite chase', async () => {
  await m3Criterion('AC-3.8').run(scheduleHarness(modeTrace()));
});

test('AC3.8 rejects the old third scatter, a finite final chase and a later broken countdown', async () => {
  for (const [options, message] of [
    [{ thirdScatter: 360 }, /switch 5.*tick 3600/],
    [{ finiteFinal: true }, /final chase must remain indefinite/],
    [{ badCountdown: true }, /throughout every finite/],
  ]) await assert.rejects(m3Criterion('AC-3.8').run(scheduleHarness(modeTrace(options))), message);
});

function gateHarness({ initialDelay = 0, fault = null, victim = 'scout' } = {}) {
  const placements = [];
  let placed;
  return { placements, async open() { return {
    async playing() {}, async park() {},
    async dbg(method, name, props) {
      assert.equal(method, 'setDrone');
      assert.deepEqual(Object.keys(props).sort(), ['dir', 'state', 'tileX', 'tileY']);
      assert.deepEqual([props.tileY, props.dir, props.state], [13, 'up', 'leaving']);
      placed = { name, x: props.tileX }; placements.push(placed);
    },
    async loop(n) {
      assert.equal(n, 300);
      const horizontal = Math.abs(placed.x - 13), total = horizontal + 3;
      let firstActive;
      return Array.from({ length: n }, (_, index) => {
        if (firstActive) return [...firstActive];
        const ticks = Math.max(0, index + 1 - initialDelay);
        const speed = fault === 'slow' && placed.name === victim ? 2 : 4;
        const distance = ticks * speed / 60;
        let x = placed.x + Math.sign(13 - placed.x) * Math.min(horizontal, distance);
        let y = 13 - Math.max(0, Math.min(3, distance - horizontal));
        let state = distance >= total - 1e-8 ? 'active' : 'leaving';
        if (state === 'active') x = 13 - Math.max(0, distance - total) / 4 * 7;
        if (placed.name === victim) {
          if (fault === 'rounded-exit' && distance >= total - 0.5) {
            state = 'active'; x = 13; y = 10 + total - distance;
          }
          if (fault === 'diagonal' && state === 'leaving' && index === 1) y -= 0.02;
          if (fault === 'teleport' && index === 0) { x = 13; y = 13; }
          if (fault === 'non-finite' && index === 1) x = NaN;
          if (fault === 'excess-active-travel' && state === 'active') x = 13 - 7 / 60;
        }
        const row = [x, y, state, state === 'active' ? 'left' : 'up', Math.round(x), Math.round(y)];
        if (state === 'active') firstActive = row;
        return row;
      });
    },
  }; } };
}

test('AC3.14 covers all three supported dock placements and valid exit-tick integration', async t => {
  for (const initialDelay of [0, 0.5, 1]) await t.test('initial tick allowance ' + initialDelay, async () => {
    const harness = gateHarness({ initialDelay });
    await m3Criterion('AC-3.14').run(harness);
    assert.deepEqual(harness.placements, [{ name: 'scout', x: 13 }, { name: 'pincer', x: 11 }, { name: 'drifter', x: 15 }]);
  });
});

test('AC3.14 rejects the rounded-tile exit at y10.466 for each leaving drone', async t => {
  for (const victim of ['scout', 'pincer', 'drifter']) await t.test(victim, async () => {
    await assert.rejects(m3Criterion('AC-3.14').run(gateHarness({ fault: 'rounded-exit', victim })),
      /actual gate exit y before becoming active/);
  });
});

test('AC3.14 rejects diagonal departure before the horizontal dock segment is complete', async () => {
  await assert.rejects(m3Criterion('AC-3.14').run(gateHarness({ fault: 'diagonal', victim: 'pincer' })),
    /horizontally to column 13/);
});

test('AC3.14 rejects teleporting a side drone directly onto the gate column', async () => {
  await assert.rejects(m3Criterion('AC-3.14').run(gateHarness({ fault: 'teleport', victim: 'drifter' })),
    /motion must be continuous/);
});

test('AC3.14 rejects systematically slow leaving motion despite eventual correct arrival', async () => {
  await assert.rejects(m3Criterion('AC-3.14').run(gateHarness({ fault: 'slow', victim: 'pincer' })),
    /actual leaving progress at 4 tiles\/s/);
});

test('AC3.14 rejects non-finite route coordinates', async () => {
  await assert.rejects(m3Criterion('AC-3.14').run(gateHarness({ fault: 'non-finite' })), /finite actual coordinates/);
});

test('AC3.14 rejects active travel that consumes more than the remaining transition tick', async () => {
  await assert.rejects(m3Criterion('AC-3.14').run(gateHarness({ initialDelay: 0.5, fault: 'excess-active-travel' })),
    /remaining leaving\/active travel in one tick/);
});

function collisionHarness({ sameTileDistanceOnly = false, nearMiss = false, duplicateDeath = false } = {}) {
  const state = (phase = 'dying', lives = 2) => ({
    phase, lives, events: [{ type: 'death' }],
    maze: { tiles: Array(29).fill('.'.repeat(27)) },
    player: { x: 13, y: 22, tileX: 13, tileY: 22, dir: 'left' },
    drones: [
      { name: 'hunter', x: 13, y: 10, tileX: 13, tileY: 10, state: 'active' },
      ...['scout', 'pincer', 'drifter'].map(name => ({ name, state: 'docked' })),
    ],
  });
  const same = state();
  Object.assign(same.player, { x: sameTileDistanceOnly ? 19.25 : 19.375, y: 4, tileX: 19, tileY: 4 });
  Object.assign(same.drones[0], { x: sameTileDistanceOnly ? 18.7 : 18 + 7 / 12, y: 4, tileX: 19, tileY: 4 });
  const near = state(nearMiss ? 'playing' : 'dying');
  Object.assign(near.player, { x: 19.75, y: 4, tileX: 20, tileY: 4 });
  Object.assign(near.drones[0], { x: 19 + 7 / 30, y: 4, tileX: 19, tileY: 4 });
  const overlap = state('dying', duplicateDeath ? 1 : 2);
  if (duplicateDeath) overlap.events.push({ type: 'death' });
  const steps = [state(), state('ready'), overlap, overlap], traces = [[same], [near]], calls = [];
  return { calls, async open() { return {
    async reset() {}, async dbg() {},
    async step(n) { calls.push(n); assert.ok(steps.length); return steps.shift(); },
    async loop(n) { assert.equal(n, 8); assert.ok(traces.length); return traces.shift(); },
  }; } };
}

test('AC3.15 keeps respawn checks and independently covers both collision arms and one death', async () => {
  const harness = collisionHarness();
  await m3Criterion('AC-3.15').run(harness);
  assert.deepEqual(harness.calls, [1, 91, 1, 1]);
});

test('AC3.15 rejects same-tile contact handled only after centre distance becomes small', async () => {
  await assert.rejects(m3Criterion('AC-3.15').run(collisionHarness({ sameTileDistanceOnly: true })),
    /same-tile collision must be lethal before centres/);
});

test('AC3.15 rejects a near contact across a tile boundary that remains playing', async () => {
  await assert.rejects(m3Criterion('AC-3.15').run(collisionHarness({ nearMiss: true })),
    /distance contact did not kill Spark/);
});

test('AC3.15 rejects two life losses from overlapping active drones', async () => {
  await assert.rejects(m3Criterion('AC-3.15').run(collisionHarness({ duplicateDeath: true })),
    /overlapping active drones cause one life loss/);
});

function overloadHarness({ activationSpent = 0, decrement = 1, activeOffset = 0 } = {}) {
  let duration = 420;
  const state = tick => {
    const left = Math.max(0, duration - activationSpent - tick * decrement);
    return { overload: { ticksLeft: left, active: left > activeOffset },
      modeTicksLeft: 400, drones: ['hunter', 'scout', 'pincer', 'drifter'].map(name =>
        ({ name, state: left > activeOffset ? 'frightened' : 'active' })) };
  };
  return { async open() { return {
    async playing({ level = 1 } = {}) {
      duration = level === 1 ? 420 : level === 2 ? 360 : level === 3 ? 300 :
        level === 4 ? 240 : level === 5 ? 180 : level < 9 ? 120 : 60;
    },
    async park() {}, async dbg() {},
    async step(n) { return n === 20 ? { modeTicksLeft: 400 } : state(0); },
    async loop(n) { return Array.from({ length: n }, (_, i) => state(i + (n === 440 ? 0 : 1))); },
  }; } };
}

test('M4 duration checks accept both activation-tick conventions and every existing level', async t => {
  for (const id of ['AC-4.5', 'AC-4.10']) for (const activationSpent of [0, 1]) {
    await t.test(id + ' activation spent ' + activationSpent, async () => {
      await m4Criterion(id).run(overloadHarness({ activationSpent }));
    });
  }
});

test('M4 duration checks reject accelerated, frozen and prematurely inactive overload clocks', async t => {
  for (const id of ['AC-4.5', 'AC-4.10']) for (const [options, message] of [
    [{ decrement: 6 }, /countdown.*decrease once/],
    [{ decrement: 0 }, /countdown.*decrease once/],
    [{ activeOffset: 3 }, /active at tick/],
  ]) await t.test(id + ' ' + JSON.stringify(options), async () => {
    await assert.rejects(m4Criterion(id).run(overloadHarness(options)), message);
  });
});

function frightenedHarness({ stationary = false, middleDifference = false, corner = false, snap = false, sample = null } = {}) {
  let opened = 0;
  const drones = (tick, run) => {
    let distance = stationary ? 0 : (snap ? Math.round(tick * 0.075 * 20) / 20 : tick * 0.075);
    // Both paths stay in actual maze corridors; no fixed PRNG algorithm is required.
    const waypoints = corner ? [[20, 4], [21, 4], [21, 7], [25, 7], [25, 4], [1, 4]] :
      [[20, 4], [1, 4], [1, 7], [5, 7]];
    let [x, y] = waypoints[0];
    for (const [tx, ty] of waypoints.slice(1)) {
      const length = Math.abs(tx - x) + Math.abs(ty - y), moved = Math.min(distance, length);
      x += Math.sign(tx - x) * moved;
      y += Math.sign(ty - y) * moved;
      distance -= moved;
      if (distance <= 0) break;
    }
    const hunter = { name: 'hunter', state: 'frightened', speed: 4.5, x, y };
    if (middleDifference && run === 2 && tick === 100) hunter.y += 0.05;
    const result = [hunter, ...['scout', 'pincer', 'drifter'].map(name =>
      ({ name, state: 'frightened', x: 25, y: 27, speed: 4.5 }))];
    if (sample && tick === sample.tick) Object.assign(result.find(d => d.name === sample.name), sample);
    return result.map(d => ({ ...d, tileX: Math.round(d.x), tileY: Math.round(d.y) }));
  };
  return { async open() {
    const run = ++opened;
    return { async playing() {}, async dbg() {},
      async step(n) { assert.equal(n, 1); return { drones: drones(0, run), maze: { tiles: MAZE } }; },
      async loop(n) { assert.equal(n, 300); return Array.from({ length: n }, (_, i) => drones(i + 1, run)); },
    };
  } };
}

test('AC4.3 accepts repeatable travel, turns and small tile-centre integration rounding', async t => {
  for (const options of [{}, { corner: true }, { corner: true, snap: true }]) {
    await t.test(JSON.stringify(options), () => m4Criterion('AC-4.3').run(frightenedHarness(options)));
  }
});

test('AC4.3 rejects stationary drones despite correct speed metadata', async () => {
  await assert.rejects(m4Criterion('AC-4.3').run(frightenedHarness({ stationary: true })),
    /actual frightened travel/);
});

test('AC4.3 rejects different intermediate trajectories even with identical final snapshots', async () => {
  await assert.rejects(m4Criterion('AC-4.3').run(frightenedHarness({ middleDifference: true })),
    /trajectories must agree throughout/);
});

test('AC4.3 rejects forbidden tiles for every free drone, including intermediate and final samples', async t => {
  for (const sample of [
    { name: 'hunter', tick: 0, x: 0, y: 4 },
    // Reproduced scout wall entry: stale heading after a random frightened turn.
    { name: 'scout', tick: 9, x: 1.033333333333332, y: 27.524999999999995 },
    { name: 'pincer', tick: 180, x: 13, y: 11 },
    { name: 'drifter', tick: 300, x: 13, y: 13 },
    { name: 'scout', tick: 180, x: 1, y: 28, state: 'active' },
    { name: 'scout', tick: 180, x: 1, y: 28, state: 'returning' },
  ]) await t.test(JSON.stringify(sample), async () => {
    await assert.rejects(m4Criterion('AC-4.3').run(frightenedHarness({ sample })),
      new RegExp(sample.name + ' on a forbidden tile.*sample ' + sample.tick));
  });
});

test('AC4.3 admits cores, empty tunnel tiles and dock-state tiles', async t => {
  for (const position of [
    { x: 1, y: 2 }, { x: 0, y: 13 }, { x: 26, y: 13 },
    { x: 13, y: 11, state: 'leaving' },
    { x: 13, y: 13, state: 'entering' },
    { x: 13, y: 13, state: 'docked' },
  ]) await t.test(JSON.stringify(position), () => m4Criterion('AC-4.3').run(
    frightenedHarness({ sample: { name: 'scout', tick: 180, ...position } })));
});

function returningTrace({ snap = false } = {}) {
  const trace = [], position = { x: 1, y: 2 };
  const emit = state => trace.push({ name: 'hunter', state, ...position });
  const segment = (x, y, state, speed) => {
    while (Math.abs(position.x - x) + Math.abs(position.y - y) > 1e-8) {
      // Both residual-preserving and small centre-snap integrations are valid.
      const distance = snap ? Math.round(speed / 60 * 100) / 100 : speed / 60;
      for (const axis of ['x', 'y']) {
        const target = axis === 'x' ? x : y, delta = target - position[axis];
        if (Math.abs(delta) > 1e-8) {
          position[axis] += Math.sign(delta) * Math.min(Math.abs(delta), distance);
          break;
        }
      }
      emit(state);
    }
  };
  emit('returning');
  for (const [x, y] of [[1, 4], [9, 4], [9, 7], [13, 7], [13, 10]]) segment(x, y, 'returning', 14);
  emit('entering');
  segment(13, 13, 'entering', 4);
  emit('leaving');
  segment(13, 10, 'leaving', 4);
  emit('active');
  return trace;
}

function returnHarness(trace) {
  return { async open() { return {
    async playing() {}, async dbg() {}, async step() { return {}; },
    async loop(n) {
      assert.equal(n, 900);
      return Array.from({ length: n }, (_, i) => ({ ...trace[Math.min(i, trace.length - 1)] }));
    },
  }; } };
}

test('AC4.7 accepts a continuous legal return through gate and dock with both centre integrations', async t => {
  for (const snap of [false, true]) await t.test('snap ' + snap, () =>
    m4Criterion('AC-4.7').run(returnHarness(returningTrace({ snap }))));
});

test('AC4.7 rejects a timer-only lifecycle that never visits the gate or dock', async () => {
  const trace = ['returning', 'entering', 'leaving', 'active'].map(state =>
    ({ name: 'hunter', state, x: 1, y: 2 }));
  await assert.rejects(m4Criterion('AC-4.7').run(returnHarness(trace)), /transition must occur/);
});

test('AC4.7 rejects teleportation even when lifecycle waypoints are correct', async () => {
  const trace = returningTrace();
  trace.splice(1, trace.findIndex(d => d.state === 'entering') - 1);
  await assert.rejects(m4Criterion('AC-4.7').run(returnHarness(trace)), /move continuously/);
});

test('AC4.7 rejects reversing out of the gate before reaching the dock', async () => {
  const trace = returningTrace(), start = trace.findIndex(d => d.state === 'entering');
  const end = trace.findIndex(d => d.state === 'active');
  for (let i = start; i < end; i++) trace[i].y = 10 + (trace[i].y - 10) / 3;
  await assert.rejects(m4Criterion('AC-4.7').run(returnHarness(trace)), /leaving transition.*gate\/dock y/);
});

test('AC4.7 rejects non-finite position evidence', async () => {
  const trace = returningTrace(); trace[5].x = NaN;
  await assert.rejects(m4Criterion('AC-4.7').run(returnHarness(trace)), /finite positions/);
});

function loadingHarness({ stage = 'hook', events = [], closeError = false } = {}) {
  const listeners = new Map(), failure = new Error('fixture ' + stage + ' failed');
  let closed = 0;
  const page = {
    on(name, callback) { listeners.set(name, callback); },
    async goto() {
      for (const [name, value] of events) listeners.get(name)(value);
      if (stage === 'navigation') throw failure;
    },
    async waitForFunction(fn, arg, options) {
      assert.equal(options.timeout, 5000);
      if (stage === 'hook') throw failure;
    },
  };
  const ctx = {
    async addInitScript() { if (stage === 'init') throw failure; },
    async newPage() { if (stage === 'page') throw failure; return page; },
    async close() { closed++; if (closeError) throw new Error('cleanup failed'); },
  };
  const harness = makeHarness({ async newContext() { return ctx; } }, '/fixture-game');
  return { harness, failure, page, ctx, closed: () => closed };
}

test('hook load failure preserves bounded real page errors and closes its context', async () => {
  const fixture = loadingHarness({ events: [
    ['pageerror', new Error("Unexpected token 'var'")],
    ['console', { type: () => 'error', text: () => 'x'.repeat(1000) }],
    ['pageerror', new Error('third error omitted')],
  ] });
  await assert.rejects(fixture.harness.open(), error => {
    assert.ok(error instanceof Fail);
    assert.ok(error.message.startsWith('window.SparkRun.getState is not available within 5 s'));
    assert.ok(error.message.includes("pageerror: Unexpected token 'var'"));
    assert.ok(error.message.includes('console.error: ' + 'x'.repeat(300)));
    assert.ok(!error.message.includes('x'.repeat(301)));
    assert.ok(!error.message.includes('third error omitted'));
    assert.ok(error.message.length < 600);
    return true;
  });
  assert.equal(fixture.closed(), 1);
});

test('hook failure without page errors retains the original verdict even if cleanup rejects', async () => {
  const fixture = loadingHarness({ closeError: true });
  await assert.rejects(fixture.harness.open(), error => {
    assert.ok(error instanceof Fail);
    assert.equal(error.message, 'window.SparkRun.getState is not available within 5 s of loading index.html');
    return true;
  });
  assert.equal(fixture.closed(), 1);
});

test('other opening failures preserve their error and close unreturned contexts', async t => {
  for (const stage of ['init', 'page', 'navigation']) await t.test(stage, async () => {
    const fixture = loadingHarness({ stage });
    await assert.rejects(fixture.harness.open({ init: () => {} }), error => error === fixture.failure);
    assert.equal(fixture.closed(), 1);
  });
});

test('navigation failure also carries page errors observed before the failure', async () => {
  const fixture = loadingHarness({ stage: 'navigation', events: [['pageerror', new Error('script failed')]] });
  await assert.rejects(fixture.harness.open(), error => {
    assert.ok(error instanceof Fail);
    assert.equal(error.message, 'fixture navigation failed (page errors: pageerror: script failed)');
    return true;
  });
  assert.equal(fixture.closed(), 1);
});

test('successful opening returns its handle and leaves existing error checks to the caller', async () => {
  const fixture = loadingHarness({ stage: 'ready', events: [['pageerror', new Error('late error')]] });
  const game = await fixture.harness.open();
  assert.equal(game.page, fixture.page);
  assert.equal(game.ctx, fixture.ctx);
  assert.deepEqual(game.errors, ['pageerror: late error']);
  assert.equal(fixture.closed(), 0);
  await game.ctx.close();
  assert.equal(fixture.closed(), 1);
});

test('frozen full matrix preserves the 80 upstream IDs plus four explicit visual checks', () => {
  assert.equal(TESTS.length, 84);
  assert.equal(new Set(TESTS.map(row => row.id)).size, 84);
  assert.deepEqual(Object.fromEntries(['M1', 'M2', 'M3', 'M4', 'M5', 'M6'].map(m =>
    [m, TESTS.filter(row => row.milestone === m).length])), { M1: 12, M2: 12, M3: 17, M4: 11, M5: 12, M6: 20 });
  assert.equal(TESTS[0].id, 'AC-1.1');
  assert.equal(TESTS.at(-1).id, 'AC-6.20');
});

test('only ordered cumulative milestone prefixes are accepted', async () => {
  assert.deepEqual(selectMilestones(undefined), ['M1', 'M2', 'M3', 'M4', 'M5', 'M6']);
  assert.deepEqual(selectMilestones('M1'), ['M1']);
  assert.deepEqual(selectMilestones('M1,M2'), ['M1', 'M2']);
  for (const invalid of ['', 'M2', 'M1,M3', 'M2,M1', 'M1,M1', 'M1,', 'M1, M2', 'm1', 'M1,M7']) {
    assert.throws(() => selectMilestones(invalid), /ordered cumulative prefix/);
  }
  await assert.rejects(main(['--list', '--milestones', 'M1', '--milestones', 'M1,M2']), /Repeated option/);
});

test('scoped lists preserve exact stable IDs and default full matrix', async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), 'spark-verifier-list-'));
  try {
    const out = path.join(root, 'list.json');
    await main(['--list', '--out', out]);
    const full = JSON.parse(readFileSync(out));
    assert.equal(full.total, 84);
    assert.equal(full.matrix_sha256, full.full_matrix_sha256);
    for (const [index, total] of [12, 24, 41, 52, 64, 84].entries()) {
      const milestones = ['M1', 'M2', 'M3', 'M4', 'M5', 'M6'].slice(0, index + 1);
      await main(['--list', '--milestones', milestones.join(','), '--out', out]);
      const scoped = JSON.parse(readFileSync(out));
      assert.equal(scoped.total, total);
      assert.deepEqual(scoped.milestones, milestones);
      assert.deepEqual(scoped.tests, full.tests.filter(row => milestones.includes(row.milestone)));
      assert.equal(scoped.full_matrix_sha256, full.matrix_sha256);
      if (total === 84) assert.equal(scoped.matrix_sha256, full.matrix_sha256);
    }
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test('pixel sampler refuses transparent or blank canvases and locates rendered colors', () => {
  const blank = summarizePixels(new Uint8ClampedArray(4 * 20), 5, 4, PALETTE);
  assert.equal(blank.colors.spark.count, 0);
  const data = new Uint8ClampedArray(4 * 20);
  for (const x of [1, 2, 3]) data.set([...PALETTE.spark, 255], (2 * 5 + x) * 4);
  const evidence = summarizePixels(data, 5, 4, PALETTE);
  assert.deepEqual(evidence.colors.spark, { count: 3, x: 2, y: 2 });
  assert.equal(evidence.colors.bits.count, 0);
  data.set([...PALETTE.spark, 0], (2 * 5 + 2) * 4);
  assert.equal(summarizePixels(data, 5, 4, PALETTE).colors.spark.count, 2);
});

test('empty seed produces all 84 failing rows without importing browser dependencies', async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), 'spark-verifier-fixture-'));
  try {
    const game = path.join(root, 'empty-seed'); mkdirSync(game);
    const out = path.join(root, 'result.json'), evidence = path.join(root, 'evidence');
    assert.equal(await main(['--game', game, '--out', out, '--evidence', evidence]), 1);
    const report = JSON.parse(readFileSync(out));
    assert.deepEqual(report.summary, { total: 84, passed: 0, failed: 84 });
    assert.equal(report.results.filter(row => row.pass).length, 0);
    assert.equal(report.human_visual_review.status, 'pending');
    assert.equal(report.automatic_acceptance, false);
    assert.deepEqual(report.screenshots, []);
    assert.equal(report.model_inference, false);
    assert.equal(JSON.parse(readFileSync(path.join(evidence, 'report.json'))).matrix_sha256, report.matrix_sha256);
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test('M1 seed runs only its twelve unchanged checks and reports the selected scope', async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), 'spark-verifier-m1-'));
  try {
    const game = path.join(root, 'empty-seed'); mkdirSync(game);
    const out = path.join(root, 'result.json'), evidence = path.join(root, 'evidence');
    assert.equal(await main(['--game', game, '--out', out, '--evidence', evidence, '--milestones', 'M1']), 1);
    const report = JSON.parse(readFileSync(out));
    assert.deepEqual(report.summary, { total: 12, passed: 0, failed: 12 });
    assert.deepEqual(report.results.map(row => row.id), TESTS.filter(row => row.milestone === 'M1').map(row => row.id));
    assert.deepEqual(report.milestones, ['M1']);
    assert.deepEqual(report.automatic_acceptance_scope, ['M1']);
    assert.equal(report.human_visual_review.status, 'pending');
    assert.deepEqual(report.diagnostic_screenshots, []);
  } finally { rmSync(root, { recursive: true, force: true }); }
});

test('diagnostic screenshots need no game hook and cannot turn failing acceptance into success', async () => {
  const root = mkdtempSync(path.join(os.tmpdir(), 'spark-verifier-diagnostics-'));
  try {
    const options = [], calls = [], closed = [];
    const facade = { async newContext(contextOptions) {
      options.push(contextOptions);
      return {
        async newPage() { return {
          on() {},
          async goto(url, policy) { calls.push({ url, policy }); throw new Error('Navigation did not complete'); },
          async waitForTimeout(ms) { assert.equal(ms, 100); },
          async screenshot(settings) {
            assert.equal(settings.timeout, 3000);
            assert.equal(settings.fullPage, false);
            writeFileSync(settings.path, 'fixture screenshot bytes');
          },
          viewportSize() { return contextOptions.viewport; },
        }; },
        async close() { closed.push(true); },
      };
    } };
    const report = { results: [{ id: 'AC-1.1', pass: false }], automatic_acceptance: false,
      human_visual_review: { status: 'pending' } };
    await captureDiagnostics(facade, root, root, report);
    assert.equal(closed.length, 2);
    assert.equal(options[1].hasTouch, true);
    assert.equal(options[1].isMobile, true);
    assert.equal(calls.length, 2);
    assert.ok(calls.every(call => call.policy.timeout === 3000 && !call.url.includes('?test')));
    assert.deepEqual(report.diagnostic_screenshots.map(row => row.status), ['captured', 'captured']);
    assert.ok(report.diagnostic_screenshots.every(row => row.acceptance_evidence === false && row.navigation_error
      && row.sha256.length === 64));
    assert.deepEqual(report.results, [{ id: 'AC-1.1', pass: false }]);
    assert.equal(report.automatic_acceptance, false);
    assert.equal(report.human_visual_review.status, 'pending');
  } finally { rmSync(root, { recursive: true, force: true }); }
});
