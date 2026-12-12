// Run only on an independently supplied positive reference, never on a model
// candidate to alter acceptance. Fault injection changes browser memory only;
// no game files are copied or edited. This script is not part of the 84 tests.
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { makeHarness } from './lib.mjs';
import visual from './visual.mjs';

const arg = key => { const at = process.argv.indexOf(key); return at < 0 ? null : process.argv[at + 1]; };
const game = arg('--game'), out = arg('--out');
if (!game || !out) throw new Error('negative-controls.mjs --game INDEPENDENT_REFERENCE --out REPORT');
const { chromium } = createRequire(import.meta.url)('playwright');
const browser = await chromium.launch({ headless: true, chromiumSandbox: true,
  executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH || undefined,
  args: ['--disable-accelerated-2d-canvas'] });

function noDrawing(includeClear = false) {
  for (const name of ['fillRect', 'strokeRect', 'fill', 'stroke', 'drawImage', 'fillText', 'strokeText', 'putImageData',
    ...(includeClear ? ['clearRect'] : [])]) CanvasRenderingContext2D.prototype[name] = function () {};
}
const cases = [
  { name: 'blank_canvas', id: 'AC-6.17', expected: /Canvas must visibly draw/, init: noDrawing },
  { name: 'frozen_rendering_despite_state_movement', id: 'AC-6.18', expected: /Rendered Spark must move left/,
    afterCapture: 'movement-before' },
  { name: 'keyboard_direction_blocked', id: 'AC-6.19', expected: /real right input did not move Spark right/,
    init: () => window.addEventListener('keydown', event => {
      if (event.code.startsWith('Arrow')) { event.preventDefault(); event.stopImmediatePropagation(); }
    }, true) },
  { name: 'touch_direction_blocked', id: 'AC-6.20', expected: /real right input did not move Spark right/,
    init: () => {
      for (const eventName of ['pointerdown', 'pointerup', 'touchstart', 'touchend', 'mousedown', 'mouseup', 'click']) {
        window.addEventListener(eventName, event => {
          if (event.target.closest && event.target.closest('#dpad')) { event.preventDefault(); event.stopImmediatePropagation(); }
        }, { capture: true, passive: false });
      }
    } },
  { name: 'console_error_is_not_a_visual_pass', id: 'AC-6.17', expected: /page errors:.*fixture deliberate error/,
    error: true },
];
const results = [];
try {
  for (const fault of cases) {
    const contexts = new Set(), opened = [];
    const facade = { async newContext(options) {
      const ctx = await browser.newContext({ ...options, offline: true, serviceWorkers: 'block', acceptDownloads: false });
      contexts.add(ctx);
      if (fault.init) await ctx.addInitScript(fault.init);
      return ctx;
    } };
    const harness = makeHarness(facade, path.resolve(game));
    const t = { gameDir: path.resolve(game),
      open: async options => {
        const g = await harness.open(options); opened.push(g);
        if (fault.error) await g.page.evaluate(() => console.error('fixture deliberate error'));
        return g;
      },
      capture: async (g, name) => {
        if (name === fault.afterCapture) await g.page.evaluate(noDrawing, true);
      },
    };
    let message = '', expectedFailure = false;
    try {
      await visual.find(item => item.id === fault.id).run(t);
      const errors = opened.flatMap(g => g.errors);
      if (errors.length) throw new Error('page errors: ' + errors.join(' | '));
      message = 'FAULT NOT DETECTED: visual test unexpectedly passed';
    } catch (error) {
      message = String(error.message || error);
      expectedFailure = fault.expected.test(message);
    } finally {
      await Promise.allSettled([...contexts].map(ctx => ctx.close()));
    }
    results.push({ fault: fault.name, test_id: fault.id, expected_failure_detected: expectedFailure,
      message: message.slice(0, 1200) });
    process.stderr.write(`${expectedFailure ? 'PASS' : 'FAIL'} negative control ${fault.name}\n`);
  }
} finally { await browser.close(); }
mkdirSync(path.dirname(path.resolve(out)), { recursive: true });
writeFileSync(out, JSON.stringify({ model_inference: false, game_files_modified: false,
  passed: results.every(result => result.expected_failure_detected), results }, null, 2));
process.exitCode = results.every(result => result.expected_failure_detected) ? 0 : 1;
