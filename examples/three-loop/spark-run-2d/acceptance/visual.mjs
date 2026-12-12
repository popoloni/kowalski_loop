// Additional operator-owned 2D checks. They inspect browser-rendered pixels;
// screenshots are evidence for a separate human review, never an automatic vote.
import { assert, eq, PHONE } from './lib.mjs';

export const PALETTE = {
  walls: [34, 197, 94], bits: [134, 239, 172], cores: [240, 171, 252],
  spark: [125, 211, 252], hunter: [250, 204, 21], scout: [52, 211, 153],
  pincer: [167, 139, 250], drifter: [203, 213, 225],
};

// Self-contained so exactly the same sampler runs in Chromium and unit fixtures.
export function summarizePixels(data, width, height, palette, tolerance = 24) {
  const colors = Object.fromEntries(Object.keys(palette).map(name => [name, { count: 0, sumX: 0, sumY: 0 }]));
  let opaque = 0;
  for (let offset = 0; offset < data.length; offset += 4) {
    if (data[offset + 3] < 200) continue;
    opaque++;
    for (const [name, rgb] of Object.entries(palette)) {
      if (rgb.every((channel, index) => Math.abs(channel - data[offset + index]) <= tolerance)) {
        colors[name].count++;
        colors[name].sumX += (offset / 4) % width;
        colors[name].sumY += Math.floor(offset / 4 / width);
      }
    }
  }
  for (const value of Object.values(colors)) {
    value.x = value.count ? value.sumX / value.count : null;
    value.y = value.count ? value.sumY / value.count : null;
    delete value.sumX; delete value.sumY;
  }
  return { width, height, opaque, colors };
}

async function pixels(g) {
  return g.page.evaluate(({ source, palette }) => {
    const canvas = document.querySelector('#game');
    if (!canvas || canvas.tagName !== 'CANVAS') throw new Error('#game canvas missing');
    const ctx = canvas.getContext('2d');
    if (!ctx || (ctx.isContextLost && ctx.isContextLost())) throw new Error('2D canvas context unavailable');
    if (canvas.width <= 0 || canvas.height <= 0 || canvas.width * canvas.height > 16_000_000) {
      throw new Error('Invalid or oversized canvas backing store');
    }
    const sample = (new Function('return (' + source + ')'))();
    return sample(ctx.getImageData(0, 0, canvas.width, canvas.height).data,
      canvas.width, canvas.height, palette);
  }, { source: summarizePixels.toString(), palette: PALETTE });
}

async function painted(g, predicate, message) {
  const deadline = Date.now() + 2500;
  let evidence;
  do {
    evidence = await pixels(g);
    if (predicate(evidence)) return evidence;
    await g.page.waitForTimeout(50);
  } while (Date.now() < deadline);
  assert(false, message + ': ' + JSON.stringify(evidence));
}

function visiblePalette(evidence) {
  const minimum = Math.max(3, Math.floor((evidence.width / 27) * (evidence.height / 29) * 0.008));
  return Object.values(evidence.colors).every(color => color.count >= minimum);
}

async function phase(g, value) {
  await g.page.waitForFunction(expected => window.SparkRun.getState().phase === expected,
    value, { timeout: 4000 });
}

// Setup may let the default leftward motion clear part of the corridor before
// the right input arrives. Observe real play long enough to cross those tiles;
// require all of the original motion and collection evidence in one snapshot.
export async function observeRightwardCollection(g, before) {
  const deadline = Date.now() + 1500;
  let after;
  do {
    await g.page.waitForTimeout(50);
    after = await g.state();
    assert(after.phase === 'playing', 'real-time simulation left playing before rightward collection');
    if (after.tick > before.tick && after.player.x > before.player.x && after.player.dir === 'right' &&
        after.score > before.score && after.bitsRemaining < before.bitsRemaining) return after;
  } while (Date.now() < deadline);
  assert(after.tick > before.tick, 'real-time simulation did not advance in playing');
  assert(after.player.x > before.player.x && after.player.dir === 'right', 'real right input did not move Spark right');
  assert(after.score > before.score && after.bitsRemaining < before.bitsRemaining,
    'real movement must collect and score a bit within 1500 ms');
}

// Real-time playtest: only browser input writes. getState() is observation only;
// there are no reset/step/input/key/debug calls in this path.
async function realPlay(t, phone) {
  const label = phone ? 'phone' : 'desktop';
  const g = await t.open({ test: false, context: phone ? PHONE : { viewport: { width: 1440, height: 900 } } });
  eq((await g.state()).phase, 'title', 'real-time session starts on title');
  await t.capture(g, label + '-title');
  if (phone) await g.page.tap('#start-classic', { timeout: 3000 });
  else await g.page.keyboard.press('Enter');
  await phase(g, 'playing');
  await painted(g, evidence => evidence.colors.spark.count >= 3, 'Spark must be rendered in real play');
  const before = await g.state();
  if (phone) await g.page.tap('#dpad button[data-dir="right"]', { timeout: 3000 });
  else await g.page.keyboard.press('ArrowRight');
  await observeRightwardCollection(g, before);
  await t.capture(g, label + '-playing');
  if (phone) await g.page.tap('#pause', { timeout: 3000 });
  else await g.page.keyboard.press('KeyP');
  await phase(g, 'paused');
  const paused = await g.state();
  const pauseStarted = Date.now();
  await g.page.waitForTimeout(1000);
  const still = await g.state();
  const pausedRate = (still.tick - paused.tick) * 1000 / (Date.now() - pauseStarted);
  assert(pausedRate >= 45 && pausedRate <= 75,
    `global clock must keep advancing at 60 ticks/s during pause, got ${pausedRate.toFixed(1)}`);
  const frozen = s => [s.player.x, s.player.y, s.score, s.drones.map(d => [d.x, d.y]),
    s.modeTicksLeft, s.overload.ticksLeft, s.bonus?.ticksLeft ?? null];
  eq(frozen(still), frozen(paused), 'entities, score and gameplay timers must stay still during real-time pause');
  assert(await g.page.locator('#overlay').isVisible(), 'pause overlay must be visibly rendered');
  await t.capture(g, label + '-paused');
  if (phone) await g.page.tap('#pause', { timeout: 3000 });
  else await g.page.keyboard.press('KeyP');
  await phase(g, 'playing');
  await t.capture(g, label + '-resumed');
}

export default [
  { id: 'AC-6.17', cls: 'visual', title: 'desktop and phone render the classic palette', async run(t) {
    for (const [label, viewport] of [['desktop', { width: 1440, height: 900 }], ['phone', { width: 390, height: 844 }]]) {
      const g = await t.open({ context: { ...(label === 'phone' ? PHONE : {}), viewport, deviceScaleFactor: 1 } });
      await g.playing({}, { invulnerable: true, freezeDrones: true });
      const evidence = await painted(g, visiblePalette, 'Canvas must visibly draw walls, bits, cores, Spark and all four drone colors');
      await t.capture(g, label + '-palette', evidence);
    }
  } },
  { id: 'AC-6.18', cls: 'visual', title: 'rendered Spark moves and collected bits disappear', async run(t) {
    const g = await t.open({ context: { viewport: { width: 900, height: 900 } } });
    await g.playing({}, { invulnerable: true, freezeDrones: true });
    const before = await painted(g, visiblePalette, 'Initial scene must be drawn before movement');
    const initial = await g.state();
    await t.capture(g, 'movement-before', before);
    await g.input('left');
    const moved = await g.step(16);
    assert(moved.player.x < initial.player.x && moved.bitsRemaining < initial.bitsRemaining && moved.score > initial.score,
      'deterministic left movement must collect bits');
    const after = await painted(g, evidence => evidence.colors.spark.count >= 3 &&
      evidence.colors.spark.x < before.colors.spark.x - before.width / 54 &&
      evidence.colors.bits.count < before.colors.bits.count,
    'Rendered Spark must move left and rendered collected bits must disappear');
    await t.capture(g, 'movement-after', after);
  } },
  { id: 'AC-6.19', cls: 'real-play', title: 'desktop game runs through real keyboard input', run: t => realPlay(t, false) },
  { id: 'AC-6.20', cls: 'real-play', title: 'phone game runs through real taps', run: t => realPlay(t, true) },
];
