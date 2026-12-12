// Offline tests of the acceptance assertions. These fixtures are state/trace
// recordings, not an alternative implementation of the game.
import test from 'node:test';
import assert from 'node:assert/strict';
import criteria from './m5.mjs';
import { MAZE, DIRS, NAMES } from './lib.mjs';

const clone = value => structuredClone(value);
const run = (id, g) => criteria.find(c => c.id === id).run({ open: async () => g });
const bonus = (name = 'Battery', value = 100) => ({ name, value, tileX: 13, tileY: 16, ticksLeft: 540 });
const drones = (hunter = {}, scout = {}) => NAMES.map(name => ({ name, state: 'active', speed: 7,
  target: { x: 9, y: 10 }, ...(name === 'hunter' ? hunter : name === 'scout' ? scout : {}) }));

function recorded(states) {
  const pending = states.map(clone), calls = [];
  return {
    calls,
    async playing() {}, async park() {}, async dbg(...args) { calls.push(['debug', ...args]); },
    async step(n) {
      calls.push(['step', n]);
      assert.ok(pending.length, 'criterion requested an unexpected extra state');
      return pending.shift();
    },
    assertConsumed() { assert.equal(pending.length, 0, 'criterion must inspect every recorded scenario'); },
  };
}

test('M5 retains exactly the twelve original criterion IDs', () => {
  assert.deepEqual(criteria.map(c => c.id), Array.from({ length: 12 }, (_, i) => `AC-5.${i + 1}`));
});

function thresholdRecording(threshold, fault = null, collectAfter = 1) {
  const tiles = MAZE.map(row => [...row]);
  let remove = threshold - 1;
  for (const row of tiles) for (let x = 0; x < row.length && remove; x++) {
    if (row[x] === '.' || row[x] === 'o') { row[x] = ' '; remove--; }
  }
  assert.equal(remove, 0, 'fixture uses the actual canonical collectible inventory');
  const before = { bitsEaten: threshold - 1, bitsRemaining: 234 - threshold, score: 0,
    maze: { tiles: tiles.map(row => row.join('')) }, player: { x: 9, y: 10 }, bonus: null, events: [] };
  let placement = null, movementSteps = 0;
  const calls = [];
  return {
    calls,
    async playing() {}, async park() {},
    async state() {
      return { ...clone(before), player: placement ? { x: placement[0], y: placement[1] } : clone(before.player) };
    },
    async dbg(name, ...args) { calls.push([name, ...args]); if (name === 'setPlayer') placement = args; },
    async step(n = 1) {
      calls.push(['step', n]);
      if (!placement) return clone(before);
      movementSteps++;
      const [x, y, dir] = placement, [dx, dy] = DIRS[dir];
      assert.equal(tiles[y][x], ' ', 'the real collection approach begins on an empty tile');
      assert.equal(tiles[y + dy][x + dx], '.', 'the actual canonical neighbor is a bit');
      const after = clone(before), row = [...after.maze.tiles[y + dy]];
      if (movementSteps < collectAfter) {
        const offset = fault === 'oscillating' && movementSteps % 2 === 0 ? 0 : 0.125;
        after.player = { x: x + dx * offset, y: y + dy * offset,
          dir: fault === 'oscillating' && offset === 0 ? 'none' : dir };
        return after;
      }
      if (fault !== 'bit-not-removed') row[x + dx] = ' ';
      after.maze.tiles[y + dy] = row.join('');
      after.bitsEaten = fault === 'extra-bit' ? threshold + 1 : threshold;
      if (fault !== 'remaining-count') after.bitsRemaining--;
      after.score = fault === 'no-score' ? 0 : 10;
      after.player = fault === 'stationary' ? { x, y } : { x: x + dx * 0.6, y: y + dy * 0.6 };
      after.bonus = fault === 'debug-only-spawn' ? null : bonus();
      after.events = [{ type: 'bonusSpawn' }];
      return after;
    },
  };
}

for (const [id, threshold, debugCounts] of [['AC-5.1', 60, [59]], ['AC-5.2', 150, [60, 89]]]) {
  test(`${id} crosses its threshold by movement through a real canonical bit`, async () => {
    const g = thresholdRecording(threshold);
    await run(id, g);
    assert.deepEqual(g.calls.filter(c => c[0] === 'eatBits').map(c => c[1]), debugCounts);
    assert.equal(g.calls.filter(c => c[0] === 'setPlayer').length, 1);
  });
  test(`${id} rejects bonus spawning implemented only by debug.eatBits`, async () => {
    await assert.rejects(run(id, thresholdRecording(threshold, 'debug-only-spawn')), /bonus.*(?:60|150)/);
  });
}
test('AC-5.1 rejects a counter-only collection with no actual movement', async () => {
  await assert.rejects(run('AC-5.1', thresholdRecording(60, 'stationary')), /Spark must actually move/);
});

test('AC-5.2 reports actual movement and counter evidence when the next bit is not reached', async () => {
  const g = thresholdRecording(150, null, 31);
  await assert.rejects(run('AC-5.2', g), error => {
    assert.match(error.message, /before player=\(9,20\), bitsEaten=149/);
    assert.match(error.message, /after player=\(9,20\.125\), bitsEaten=149/);
    assert.match(error.message, /next bit=\(9,21\), direction=down/);
    assert.match(error.message, /observed movement ticks \[1: player=\(9,20\.125\), direction=down, bitsEaten=149/);
    assert.doesNotMatch(error.message, /before checking bonus spawning/);
    assert.match(error.message, /expected 150, got 149/);
    assert.ok(error.message.length <= 600, "observed trace and expected/got fit the runner message cap");
    return true;
  });
  const placement = g.calls.findIndex(c => c[0] === 'setPlayer');
  assert.deepEqual(g.calls.slice(placement + 1), Array.from({ length: 30 }, () => ['step', 1]),
    'failure still allows exactly thirty single ticks to reach the real bit');
});
test('AC-5.2 reports six consecutive observed ticks without hiding oscillation or direction changes', async () => {
  const g = thresholdRecording(150, 'oscillating', 31);
  await assert.rejects(run('AC-5.2', g), error => {
    assert.match(error.message, /before player=\(9,20\), bitsEaten=149/);
    assert.match(error.message, /after player=\(9,20\), bitsEaten=149/);
    assert.match(error.message, /next bit=\(9,21\), direction=down/);
    const trace = error.message.match(/observed movement ticks \[(.*?)\]/)?.[1];
    assert.ok(trace, 'failure includes the observed per-tick trace');
    assert.deepEqual(trace.split('; '), Array.from({ length: 6 }, (_, i) =>
      `${i + 1}: player=(9,${i % 2 === 0 ? '20.125' : '20'}), direction=${i % 2 === 0 ? 'down' : 'none'}, bitsEaten=149`));
    assert.match(error.message, /expected 150, got 149/);
    assert.ok(error.message.length <= 600, "observed trace and expected/got fit the runner message cap");
    return true;
  });
  const placement = g.calls.findIndex(c => c[0] === 'setPlayer');
  assert.deepEqual(g.calls.slice(placement + 1), Array.from({ length: 30 }, () => ['step', 1]),
    'diagnostic sampling must not add, skip or batch movement ticks');
});
test('AC-5.2 still accepts real collection on the thirtieth tick', async () => {
  const g = thresholdRecording(150, null, 30);
  await run('AC-5.2', g);
  const placement = g.calls.findIndex(c => c[0] === 'setPlayer');
  assert.equal(g.calls.slice(placement + 1).length, 30);
});
for (const [fault, diagnostic] of [
  ['extra-bit', /expected 150, got 151/],
  ['no-score', /real threshold collection score and remaining count/],
  ['remaining-count', /real threshold collection score and remaining count/],
  ['bit-not-removed', /the approached real bit was removed/],
]) test(`AC-5.2 retains its collection rejection for ${fault}`, async () => {
  await assert.rejects(run('AC-5.2', thresholdRecording(150, fault)), diagnostic);
});

function expiryRecording(keepOnDeath = false) {
  return recorded([
    { bonus: bonus() },
    { bonus: null, events: [{ type: 'bonusExpired' }] },
    { bonus: bonus() },
    { phase: 'dying', bonus: keepOnDeath ? bonus() : null },
  ]);
}
test('AC-5.3 accepts expiry followed by non-vacuous death cleanup', async () => {
  const g = expiryRecording(); await run('AC-5.3', g); g.assertConsumed();
  assert.deepEqual(g.calls.filter(c => c[0] === 'step').map(c => c[1]), [538, 4, 1, 1]);
});
test('AC-5.3 rejects a bonus that survives death despite correct expiry', async () => {
  await assert.rejects(run('AC-5.3', expiryRecording(true)), /death must remove an unconsumed bonus/);
});

function speedRecording(fault = null) {
  const states = [];
  for (const [level, normal, overloaded, active, frightened, tunnel] of [
    [1, 7.5, 8, 7, 4.5, 3.5], [2, 8.5, 9, 8, 5, 4], [4, 8.5, 9, 8, 5, 4],
    [5, 9, 9, 8.5, 5.5, 4.5], [9, 9, 9, 8.5, 5.5, 4.5],
  ]) {
    states.push({ player: { speed: normal, x: 20 - 2 * (fault === 'normal-travel' && level === 2 ? 7.5 : normal) / 60, y: 4 },
      drones: drones({ speed: active, x: 20 - 2 * (fault === 'active-travel' && level === 2 ? 7 : active) / 60, y: 27 },
        { speed: tunnel, x: 3 - 2 * (fault === 'tunnel-travel' && level === 2 ? 3.5 : tunnel) / 60, y: 13 }) });
    states.push({ drones: drones({ state: 'frightened', speed: frightened }) });
    states.push({ overload: { active: true },
      player: { speed: fault === 'reported-speed' && level === 2 ? normal : overloaded,
        x: 20 - 2 * (fault === 'actual-speed' && level === 2 ? normal : overloaded) / 60, y: 4 },
      drones: drones({ state: 'frightened', speed: frightened,
        x: 20 - 2 * (fault === 'frightened-travel' && level === 2 ? 4.5 : frightened) / 60, y: 27 },
        { state: 'frightened', speed: tunnel,
          x: 3 - 2 * (fault === 'frightened-tunnel-travel' && level === 2 ? 3.5 : tunnel) / 60, y: 13 }) });
  }
  return recorded(states);
}
test('AC-5.7 accepts normal and overload tables, including actual Spark displacement', async () => {
  const g = speedRecording(); await run('AC-5.7', g); g.assertConsumed();
});
test('AC-5.7 rejects an unchanged Spark speed during level 2 overload', async () => {
  await assert.rejects(run('AC-5.7', speedRecording('reported-speed')), /Spark overload speed on level 2/);
});
test('AC-5.7 rejects a correct reported speed with slower actual movement', async () => {
  await assert.rejects(run('AC-5.7', speedRecording('actual-speed')), /Spark actual overload travel on level 2/);
});
test('AC-5.7 displacement scenarios use straight corridors with no turn, wrap or next centre within two ticks', () => {
  for (const [x, y] of [[20, 4], [20, 27], [3, 13]]) {
    assert.equal(MAZE[y - 1][x], '#');
    assert.equal(MAZE[y + 1][x], '#');
    assert.ok(' .o'.includes(MAZE[y][x - 1]));
    assert.ok(' .o'.includes(MAZE[y][x + 1]));
    assert.ok(x > 1 && x < 25);
  }
  assert.ok(2 * 9 / 60 < 1, 'maximum measured speed cannot reach another tile centre');
});
for (const [fault, diagnostic] of [
  ['normal-travel', /Spark actual normal travel on level 2/],
  ['active-travel', /active drone actual travel on level 2/],
  ['tunnel-travel', /tunnel drone actual travel on level 2/],
  ['frightened-travel', /frightened drone actual travel on level 2/],
  ['frightened-tunnel-travel', /frightened tunnel actual travel on level 2/],
]) test(`AC-5.7 rejects ${fault} retaining level-1 movement despite correct level-2 speed fields`, async () => {
  await assert.rejects(run('AC-5.7', speedRecording(fault)), diagnostic);
});

function scheduleRecording(fault = null) {
  let level;
  return {
    async playing(options) { level = options.level; }, async park() {},
    async loop(n) {
      const switches = level === 2 ? [300, 1800, 2100, 3600, 3780] : [240, 2040, 2280];
      if (fault === 'level2-third-scatter' && level === 2) switches[4] += 120;
      if (fault === 'level5-extra-switch' && level === 5) switches.push(3000);
      return Array.from({ length: n }, (_, i) => {
        const tick = i + 1, interval = switches.filter(boundary => boundary <= tick).length;
        let left = switches[interval] === undefined ? -1 : switches[interval] - tick;
        if (fault === `level${level}-finite-final` && interval === switches.length) left = 100000 - tick;
        if (fault === 'level2-late-countdown' && level === 2 && tick === 2500) left += 10;
        return [tick, interval % 2 ? 'chase' : 'scatter', left];
      });
    },
  };
}
test('AC-5.8 accepts both complete schedules and an extended indefinite final chase', async () => {
  await run('AC-5.8', scheduleRecording());
});
for (const [fault, diagnostic] of [
  ['level2-third-scatter', /level 2 switch #5/],
  ['level2-finite-final', /level 2: final chase must remain indefinite/],
  ['level5-finite-final', /level 5: final chase must remain indefinite/],
  ['level2-late-countdown', /count down throughout every finite interval/],
  ['level5-extra-switch', /level 5 complete schedule switch count/],
]) test(`AC-5.8 rejects ${fault} after otherwise correct early transitions`, async () => {
  await assert.rejects(run('AC-5.8', scheduleRecording(fault)), diagnostic);
});

function overdriveRecording(fault = null) {
  const spark = (remaining, overloaded = false) => {
    const kind = overloaded ? 'overload' : 'normal';
    const expected = overloaded ? 8 : 7.5;
    const accelerated = expected * (remaining <= 10 ? 1.10 : 1.05);
    return { tileX: 20, tileY: 4, dir: 'left',
      speed: fault === `spark-${kind}-reported-${remaining}` ? accelerated : expected,
      x: 20 - (fault === `spark-${kind}-travel-${remaining}` ? accelerated : expected) / 60, y: 4 };
  };
  return recorded([
    { drones: drones({ speed: 7 }) },
    { bitsRemaining: 20, mode: 'scatter', player: spark(20), drones: drones({ speed: 7.35, target: { x: 20, y: 4 } }) },
    { bitsRemaining: 10, player: spark(10), drones: drones({ speed: 7.7 }) },
    { drones: drones({ speed: fault === 'tunnel' ? 3.85 : 3.5 }, { speed: fault === 'scout' ? 7.7 : 7 }) },
    { overload: { active: true } },
    { bitsRemaining: 10, overload: { active: true }, player: spark(10, true),
      drones: drones({ state: 'frightened', speed: fault === 'frightened' ? 4.95 : 4.5 }) },
    { drones: drones({ state: 'returning', speed: fault === 'returning' ? 15.4 : fault === 'returning-tunnel' ? 3.5 : 14 }) },
  ]);
}
test('AC-5.10 accepts hunter-only overdrive, unchanged Spark travel and tunnel precedence', async () => {
  const g = overdriveRecording(); await run('AC-5.10', g); g.assertConsumed();
  assert.deepEqual(g.calls.filter(c => c[0] === 'step').map(c => c[1]), [1, 1, 1, 1, 1, 1, 1]);
  assert.equal(g.calls.filter(c => c[0] === 'debug' && c[1] === 'setPlayer' && c[2] === 20 && c[3] === 4 && c[4] === 'left').length, 3);
});
test('AC-5.10 Spark samples use an already cleared straight corridor', () => {
  const tiles = MAZE.map(row => [...row]);
  let remove = 213;
  for (const row of tiles) for (let x = 0; x < row.length && remove; x++) {
    if (row[x] === '.' || row[x] === 'o') { row[x] = ' '; remove--; }
  }
  assert.equal(remove, 0);
  assert.deepEqual([tiles[4][19], tiles[4][20], tiles[4][21]], [' ', ' ', ' ']);
  assert.deepEqual([MAZE[3][20], MAZE[5][20]], ['#', '#']);
  assert.ok(8 * 1.10 / 60 < 0.5, 'even an incorrectly accelerated sample cannot reach another tile');
});
for (const [kind, remaining] of [['normal', 20], ['normal', 10], ['overload', 10]]) {
  test('AC-5.10 rejects Spark ' + kind + ' overdrive in its speed field with ' + remaining + ' collectibles', async () => {
    await assert.rejects(run('AC-5.10', overdriveRecording('spark-' + kind + '-reported-' + remaining)),
      new RegExp('Spark ' + kind + ' speed with ' + remaining + ' collectibles left'));
  });
  test('AC-5.10 rejects faster actual Spark ' + kind + ' travel despite its correct speed field with ' + remaining + ' collectibles', async () => {
    await assert.rejects(run('AC-5.10', overdriveRecording('spark-' + kind + '-travel-' + remaining)),
      new RegExp('Spark actual ' + kind + ' travel with ' + remaining + ' collectibles left'));
  });
}
for (const [fault, diagnostic] of [
  ['tunnel', /tunnel speed overrides hunter overdrive/],
  ['scout', /overdrive must not accelerate another active drone/],
  ['frightened', /overdrive must not accelerate a frightened hunter/],
  ['returning', /returning speed ignores overdrive/],
  ['returning-tunnel', /returning speed ignores overdrive/],
]) test(`AC-5.10 rejects incorrect ${fault} speed precedence`, async () => {
  await assert.rejects(run('AC-5.10', overdriveRecording(fault)), diagnostic);
});

function nextLevelRecording(fault = null) {
  return recorded([
    { score: 10000, lives: fault === 'unearned-life' ? 3 : 4, extraLifeAwarded: true,
      bitsEaten: 1, events: [{ type: 'extraLife' }] },
    { bonus: bonus() },
    { phase: 'levelComplete', score: 10010, bonus: fault === 'keep-bonus' ? bonus() : null },
    { level: 2, phase: 'ready', bitsRemaining: 233, score: 10010,
      lives: fault === 'reset-lives' ? 3 : 4, extraLifeAwarded: fault !== 'reset-award' },
    { phase: 'playing', modeTicksLeft: 295, lives: fault === 'duplicate-life' ? 5 : 4, extraLifeAwarded: true,
      player: { moving: fault !== 'stopped', speed: fault === 'old-speed' ? 7.5 : 8.5,
        dir: fault === 'wrong-direction' ? 'right' : 'left',
        x: fault === 'stopped' || fault === 'no-displacement' ? 13 : fault === 'wrong-direction' ? 13.7 : 12.3, y: 22 } },
    { bonus: bonus('Capacitor', 300) },
  ]);
}
test('AC-5.12 accepts next-level tables, preserved earned life and real leftward movement after clearing a bonus', async () => {
  const g = nextLevelRecording(); await run('AC-5.12', g); g.assertConsumed();
  assert.deepEqual(g.calls.filter(c => c[0] === 'debug'), [
    ['debug', 'setPlayer', 1, 1, 'left'], ['debug', 'eatBits', 231],
    ['debug', 'setPlayer', 23, 27, 'right'], ['debug', 'eatBits', 60],
  ]);
});
test('AC-5.12 rejects a bonus carried into level completion', async () => {
  await assert.rejects(run('AC-5.12', nextLevelRecording('keep-bonus')), /level completion must remove an unconsumed bonus/);
});
for (const [fault, diagnostic] of [
  ['unearned-life', /a real bit must earn the extra life/],
  ['reset-lives', /lives,extraLifeAwarded.*after completing level 1/],
  ['reset-award', /lives,extraLifeAwarded.*after completing level 1/],
  ['duplicate-life', /must not award another extra life/],
  ['stopped', /must resume moving left/],
  ['wrong-direction', /must resume moving left/],
  ['no-displacement', /must actually move left/],
  ['old-speed', /Spark speed on level 2/],
]) test(`AC-5.12 rejects ${fault} on a new level`, async () => {
  await assert.rejects(run('AC-5.12', nextLevelRecording(fault)), diagnostic);
});
