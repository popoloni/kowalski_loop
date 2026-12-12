// Shared helpers for the hidden acceptance suite (operator-owned; executors never see this code).
import { readFileSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
export const MAZE = readFileSync(path.join(here, '..', 'spec', 'maze.txt'), 'utf8').replace(/\n$/, '').split('\n');
export const W = 27, H = 29;
export const DIRS = { up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0] };
export const OPP = { up: 'down', down: 'up', left: 'right', right: 'left' };
export const NAMES = ['hunter', 'scout', 'pincer', 'drifter'];
export const tileAt = (c, r) => (r < 0 || r >= H) ? '#' : MAZE[r][((c % W) + W) % W];
export const inTunnel = (c, r) => r === 13 && (c <= 4 || c >= 22);
export const PARK = [9, 10, 'up']; // bit-free ring tile; moving up is blocked

export class Fail extends Error {}
export function assert(cond, msg) { if (!cond) throw new Fail(msg); }
export function eq(actual, expected, msg) {
  const a = JSON.stringify(actual), e = JSON.stringify(expected);
  if (a !== e) throw new Fail(`${msg}: expected ${e}, got ${a}`);
}
export function near(actual, expected, tol, msg) {
  if (typeof actual !== 'number' || Math.abs(actual - expected) > tol) throw new Fail(`${msg}: expected ${expected} ±${tol}, got ${actual}`);
}
export const drone = (s, name) => s.drones.find(d => d.name === name);

export function makeHarness(browser, gameDir) {
  const url = (test, query = '') => pathToFileURL(path.join(gameDir, 'index.html')).href + (test ? `?test=1${query}` : (query ? `?${query.slice(1)}` : ''));
  return {
    async open({ test = true, context = {}, init = null, query = '' } = {}) {
      const ctx = await browser.newContext(context);
      let page;
      const errors = [], requests = [];
      try {
        if (init) await ctx.addInitScript(init);
        page = await ctx.newPage();
        page.on('pageerror', e => errors.push('pageerror: ' + String(e.message || e).slice(0, 300)));
        page.on('console', m => { if (m.type() === 'error') errors.push('console.error: ' + m.text().slice(0, 300)); });
        page.on('request', r => requests.push(r.url()));
        await page.goto(url(test, query));
        try {
          await page.waitForFunction(() => window.SparkRun && typeof window.SparkRun.getState === 'function', null, { timeout: 5000 });
        } catch { throw new Fail('window.SparkRun.getState is not available within 5 s of loading index.html'); }
      } catch (error) {
        // open() has not returned a handle, so the caller cannot recover these
        // page errors from g.errors. Preserve bounded, observed diagnostics.
        const message = error instanceof Fail ? error.message : String(error.message || error).split('\n')[0].slice(0, 200);
        const failure = errors.length ? new Fail(message + ' (page errors: ' + errors.slice(0, 2).join(' | ') + ')') : error;
        await ctx.close().catch(() => {});
        throw failure;
      }
      const call = (expr, arg) => page.evaluate(([e, a]) => {
        const f = new Function('S', 'a', 'return (' + e + ')');
        return f(window.SparkRun, a);
      }, [expr, arg]);
      const g = {
        page, ctx, errors, requests,
        reset: (o = {}) => call('S.reset(a)', o),
        step: (n = 1) => call('S.step(a)', n),
        state: () => call('S.getState()'),
        input: d => call('S.input(a)', d),
        key: c => call('S.key(a)', c),
        dbg: (fn, ...args) => call(`S.debug.${fn}(...a)`, args),
        // run a loop inside the page: body is a function source (S, i, out) => void
        loop: (n, body, setup = '') => page.evaluate(([n, body, setup]) => {
          const S = window.SparkRun; const out = [];
          if (setup) (new Function('S', setup))(S);
          const f = new Function('S', 'i', 'out', body);
          for (let i = 0; i < n; i++) f(S, i, out);
          return out;
        }, [n, body, setup]),
        reload: async () => {
          await page.reload();
          await page.waitForFunction(() => window.SparkRun && typeof window.SparkRun.getState === 'function', null, { timeout: 5000 });
        },
        // Spark parked on a bit-free tile, drones harmless
        async playing(opts = {}, flags = { invulnerable: true }) {
          await g.reset({ phase: 'playing', ...opts });
          await g.dbg('setFlags', flags);
          return g.state();
        },
        async park() { await g.dbg('setPlayer', ...PARK); },
      };
      return g;
    },
    url,
  };
}

// v1.3 on-screen controls: what a test needs to know about a control, and clicking or tapping it.
export const PHONE = { hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } };
export const ui = (g, sel) => g.page.evaluate(sel => {
  const e = document.querySelector(sel); if (!e) return null;
  const r = e.getBoundingClientRect(), ov = document.querySelector('#overlay');
  const visible = !!(e.checkVisibility && e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) && r.width > 0 && r.height > 0;
  return { tag: e.tagName.toLowerCase(), visible, inOverlay: !!ov && ov !== e && ov.contains(e),
    w: Math.round(r.width * 10) / 10, h: Math.round(r.height * 10) / 10, l: r.left, t: r.top, r: r.right, b: r.bottom,
    vw: window.innerWidth, vh: window.innerHeight };
}, sel);
export const shown = async (g, sel) => { const b = await ui(g, sel); return !!(b && b.visible); };
export async function control(g, sel, { phase, name = null, min = 44 } = {}) {
  const b = await ui(g, sel);
  assert(b, `${sel}: no element with this id in the page`);
  assert(b.tag === 'button', `${sel} must be a <button>, found <${b.tag}>`);
  assert(b.visible, `${sel} must be visible in phase ${phase}`);
  if (name) {
    // Playwright's role selector computes the accessible name, including
    // aria-labelledby precedence and exclusion of aria-hidden descendants.
    const named = g.page.getByRole('button', { name }).and(g.page.locator(sel));
    assert(await named.count() === 1, `${sel}: its computed accessible name must match ${String(name)}`);
  }
  if (min) assert(b.w >= min && b.h >= min, `${sel} must be at least ${min}×${min} CSS px so that it can be tapped; found ${b.w}×${b.h}`);
  return b;
}
export function inViewport(b, sel) {
  assert(b.l >= -1 && b.t >= -1 && b.r <= b.vw + 1 && b.b <= b.vh + 1,
    `${sel} must lie fully inside the ${b.vw}×${b.vh} viewport without scrolling; its box is left ${Math.round(b.l)}, top ${Math.round(b.t)}, right ${Math.round(b.r)}, bottom ${Math.round(b.b)}`);
}
export async function press(g, sel, how = 'click') {
  try {
    if (how === 'tap') await g.page.tap(sel, { timeout: 3000 }); else await g.page.click(sel, { timeout: 3000 });
  } catch (e) {
    const lines = String(e && e.message || e).split('\n').map(l => l.trim()).filter(Boolean);
    const why = lines.filter(l => /intercepts pointer events|not visible|not stable|not enabled|outside of the viewport|detached/.test(l)).pop() || lines[0];
    throw new Fail(`${how === 'tap' ? 'tapping' : 'clicking'} ${sel} failed (${why.slice(0, 180)}). The button must be visible and receive pointer events; if #overlay lets pointer events through, its buttons need pointer-events: auto`);
  }
}
