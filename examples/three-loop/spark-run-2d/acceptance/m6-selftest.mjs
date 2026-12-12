// Read-only recordings exercise the real-play assertions, without a game or model.
import test from 'node:test';
import assert from 'node:assert/strict';
import { observeRightwardCollection } from './visual.mjs';
import m6 from './m6.mjs';
import { MAZE } from './lib.mjs';

const before = { phase: 'playing', tick: 132, score: 10, bitsRemaining: 232,
  player: { x: 11.5, y: 22, dir: 'left' } };

function observation(t, sample) {
  let elapsed = 0, reads = 0;
  t.mock.method(Date, 'now', () => 1000 + elapsed);
  const g = {
    page: { async waitForTimeout(ms) { assert.equal(ms, 50); elapsed += ms; } },
    async state() { reads++; return sample(elapsed); },
  };
  return { g, elapsed: () => elapsed, reads: () => reads };
}

function moving(elapsed) {
  const x = Math.min(17, before.player.x + elapsed * 7.5 / 1000);
  // From x=11.5, the rightward path first recrosses cleared tiles and the
  // empty start tile. The first new bit is tile14, entered at x>=13.5.
  const collected = x >= 13.5;
  return { ...before, tick: before.tick + Math.floor(elapsed * 60 / 1000),
    player: { x, y: 22, dir: 'right' },
    score: before.score + (collected ? 10 : 0), bitsRemaining: before.bitsRemaining - (collected ? 1 : 0) };
}

test('real-play accepts delayed setup after retracing cleared tiles beyond 250 ms', async t => {
  const fixture = observation(t, moving);
  assert.equal(moving(250).score, before.score, 'the old fixed delay rejects this valid trajectory');
  const after = await observeRightwardCollection(fixture.g, before);
  assert.equal(fixture.elapsed(), 300);
  assert.equal(after.player.x, 13.75);
  assert.equal(after.score, before.score + 10);
  assert.equal(after.bitsRemaining, before.bitsRemaining - 1);
});

test('real-play finishes promptly when movement and a new collectible are already observed', async t => {
  const fixture = observation(t, () => moving(300));
  await observeRightwardCollection(fixture.g, before);
  assert.equal(fixture.elapsed(), 50);
  assert.equal(fixture.reads(), 1);
});

for (const [label, sample, message] of [
  ['stationary despite score changes', ms => ({ ...moving(ms), player: { ...before.player, dir: 'right' } }),
    /did not move Spark right/],
  ['movement with no collection', ms => ({ ...moving(ms), score: before.score, bitsRemaining: before.bitsRemaining }),
    /collect and score a bit/],
  ['score increase without collectible removal', ms => ({ ...moving(ms), bitsRemaining: before.bitsRemaining }),
    /collect and score a bit/],
  ['collectible removal without score', ms => ({ ...moving(ms), score: before.score }),
    /collect and score a bit/],
  ['movement and collection with a frozen global tick', ms => ({ ...moving(ms), tick: before.tick }),
    /simulation did not advance/],
]) test('real-play rejects ' + label + ' within the fixed observation budget', async t => {
  const fixture = observation(t, sample);
  await assert.rejects(observeRightwardCollection(fixture.g, before), message);
  assert.equal(fixture.elapsed(), 1500);
  assert.equal(fixture.reads(), 30);
});

test('real-play fails immediately if the game leaves playing before collection', async t => {
  const fixture = observation(t, ms => ({ ...moving(ms), phase: 'dying' }));
  await assert.rejects(observeRightwardCollection(fixture.g, before), /left playing/);
  assert.equal(fixture.elapsed(), 50);
});

const keyboardCriterion = m6.find(row => row.id === 'AC-6.2');
const soakCriterion = m6.find(row => row.id === 'AC-6.14');
const keyDirections = { ArrowUp: 'up', KeyW: 'up', ArrowDown: 'down', KeyS: 'down',
  ArrowLeft: 'left', KeyA: 'left', ArrowRight: 'right', KeyD: 'right' };

function keyboardFixture({ ignored = null, immediate = false } = {}) {
  let player;
  const g = {
    async playing() {},
    async dbg(name, x, y, dir) {
      assert.equal(name, 'setPlayer');
      player = { x, y, dir, nextDir: null };
    },
    async input(dir) { player.nextDir = dir; },
    async state() { return { player: { ...player } }; },
    page: { keyboard: { async press(key) {
      if (key !== ignored) player[immediate ? 'dir' : 'nextDir'] = keyDirections[key];
    } } },
  };
  return { async open() { return g; } };
}

for (const immediate of [false, true]) test('keyboard criterion accepts ' + (immediate ? 'applied' : 'buffered') + ' direction input', async () => {
  await keyboardCriterion.run(keyboardFixture({ immediate }));
});

for (const ignored of Object.keys(keyDirections)) test('keyboard criterion rejects a missing ' + ignored + ' handler', async () => {
  await assert.rejects(keyboardCriterion.run(keyboardFixture({ ignored })), new RegExp('key ' + ignored));
});

// Replay complete observations through the actual soak criterion, including a
// one-tick defect between the old five-tick samples and on the final tick.
function soakFixture(change = () => {}) {
  let tick = 0;
  const g = {
    errors: [], async playing() {},
    async loop(n, body) {
      assert.equal(n, 20000);
      const out = [], check = new Function('S', 'i', 'out', body);
      const S = { input() {}, debug: { eatBits() {} }, step() {
        tick++;
        const s = { tick, level: 1 + Math.floor(tick / 2500), phase: 'playing',
          bitsRemaining: 233, maze: { tiles: MAZE },
          player: { x: 1, y: 1, tileX: 1, tileY: 1 },
          drones: ['hunter', 'scout', 'pincer', 'drifter'].map(name => ({ name,
            state: 'active', x: 1, y: 1, tileX: 1, tileY: 1 })) };
        change(s);
        return s;
      } };
      for (let i = 0; i < n; i++) check(S, i, out);
      return out;
    },
  };
  return { async open() { return g; } };
}

test('soak checks accept valid observations throughout 20000 ticks', async () => {
  await soakCriterion.run(soakFixture());
});

for (const tick of [2, 20000]) test('soak rejects a one-tick invariant failure at tick ' + tick, async () => {
  await assert.rejects(soakCriterion.run(soakFixture(s => {
    if (s.tick === tick) s.bitsRemaining--;
  })), /invariant violations.*bitsRemaining/);
});

test('soak accepts the explicit tunnel wrap interval, including negative fractional x', async () => {
  await soakCriterion.run(soakFixture(s => {
    s.player = { x: -0.25, y: 13, tileX: 0, tileY: 13 };
  }));
});

for (const state of ['docked', 'leaving', 'entering']) test('soak allows ' + state + ' drones on gate and dock tiles', async () => {
  await soakCriterion.run(soakFixture(s => {
    Object.assign(s.drones[0], { state, x: 13, y: s.tick % 2 ? 11 : 12,
      tileX: 13, tileY: s.tick % 2 ? 11 : 12 });
  }));
});

for (const state of ['active', 'frightened', 'returning']) test('soak rejects ' + state + ' drones on the gate, even for one tick', async () => {
  await assert.rejects(soakCriterion.run(soakFixture(s => {
    if (s.tick === 2) Object.assign(s.drones[0], { state, x: 13, y: 11, tileX: 13, tileY: 11 });
  })), /invariant violations.*hunter/);
});

test('soak rejects unknown drone states instead of granting gate access', async () => {
  await assert.rejects(soakCriterion.run(soakFixture(s => {
    if (s.tick === 2) Object.assign(s.drones[0], { state: 'invalid', x: 13, y: 11, tileX: 13, tileY: 11 });
  })), /invariant violations.*hunter/);
});


const highScoreCriterion = m6.find(row => row.id === 'AC-6.7');

// Replay state/HUD/storage observations through the complete criterion. These
// recordings model neither movement nor scoring; the game must supply those.
function highScoreFixture(change = () => {}) {
  const recording = {
    gameOver: { phase: 'gameOver' }, stored: '5000',
    reloaded: { highScore: 5000 }, reloadedHud: '5000',
    live: [0, 5000].map(score => ({
      before: { phase: 'playing', score, highScore: 5000, bitsRemaining: 233 },
      after: { phase: 'playing', score: score + 10, highScore: Math.max(5000, score + 10), bitsRemaining: 232 },
      hud: String(Math.max(5000, score + 10)),
    })),
  };
  change(recording);
  const calls = [];
  let state, hud, live = null, liveIndex = 0;
  const g = {
    async reset(options = {}) {
      calls.push(['reset', options]);
      state = options.phase ? { ...options } : structuredClone(recording.reloaded);
      hud = recording.reloadedHud;
    },
    async dbg(...args) {
      calls.push(['debug', ...args]);
      assert.ok(args[0] === 'kill' || JSON.stringify(args) === JSON.stringify(['setPlayer', 20, 4, 'left']));
    },
    async step(ticks) {
      calls.push(['step', ticks]);
      if (ticks === 95) state = structuredClone(recording.gameOver);
      else if (ticks === 1) state = structuredClone(recording.reloaded);
      else {
        assert.equal(ticks, 2);
        assert.ok(live);
        state = structuredClone(live.after);
        hud = live.hud;
      }
      return structuredClone(state);
    },
    async reload() { calls.push(['reload']); },
    async playing(options, flags) {
      calls.push(['playing', options, flags]);
      assert.deepEqual(options, { score: [0, 5000][liveIndex] });
      assert.deepEqual(flags, { invulnerable: true, freezeDrones: true });
      live = recording.live[liveIndex++];
      state = structuredClone(live.before);
    },
    async state() { return structuredClone(state); },
    page: { async evaluate(fn) {
      const storage = { getItem(key) {
        assert.equal(key, 'sparkrun.highScore');
        calls.push(['storage']);
        return recording.stored;
      } };
      const document = { querySelector(selector) {
        assert.equal(selector, '#high-score');
        calls.push(['hud']);
        return { textContent: hud };
      } };
      return new Function('localStorage', 'document', 'return (' + fn.toString() + ')()')(storage, document);
    } },
  };
  return { calls, async open() { return g; } };
}

test('high score preserves persistence checks and updates state/HUD through ordinary collection', async () => {
  const fixture = highScoreFixture();
  await highScoreCriterion.run(fixture);
  assert.deepEqual(fixture.calls.slice(0, 9), [
    ['reset', { phase: 'playing', lives: 1, score: 5000 }],
    ['debug', 'kill'], ['step', 95], ['storage'], ['reload'],
    ['reset', {}], ['step', 1], ['hud'],
    ['playing', { score: 0 }, { invulnerable: true, freezeDrones: true }],
  ]);
  assert.deepEqual(fixture.calls.filter(row => row[0] === 'step'), [
    ['step', 95], ['step', 1], ['step', 2], ['step', 2],
  ]);
  assert.equal(fixture.calls.filter(row => row[0] === 'hud').length, 3);
});

for (const [label, change, message] of [
  ['missing game-over transition', r => { r.gameOver.phase = 'dying'; }, /phase after losing the only life/],
  ['missing stored record', r => { r.stored = null; }, /localStorage/],
  ['missing reloaded state record', r => { r.reloaded.highScore = 0; }, /highScore after reload/],
  ['missing reloaded HUD record', r => { r.reloadedHud = '0'; }, /#high-score text after reload/],
  ['record overwritten by a lower live score', r => { r.live[0].after.highScore = 10; }, /highScore immediately.*score 0/],
  ['HUD overwritten by a lower live score', r => { r.live[0].hud = '10'; }, /#high-score immediately.*score 0/],
  ['new record delayed until game over', r => { r.live[1].after.highScore = 5000; }, /highScore immediately.*score 5000/],
  ['new record missing from the HUD', r => { r.live[1].hud = '5000'; }, /#high-score immediately.*score 5000/],
  ['score increase without bit removal', r => { r.live[1].after.bitsRemaining = 233; }, /requires ordinary bit collection/],
  ['bit removal without scoring', r => { r.live[1].after.score = 5000; }, /requires ordinary bit collection/],
  ['collection outside playing', r => { r.live[1].after.phase = 'gameOver'; }, /phase during live high-score collection/],
]) test('high-score criterion rejects ' + label, async () => {
  await assert.rejects(highScoreCriterion.run(highScoreFixture(change)), message);
});
