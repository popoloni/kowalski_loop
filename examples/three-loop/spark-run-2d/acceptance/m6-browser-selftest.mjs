// Real browser fixtures for accessibility computation; no product or model calls.
// Set SPARK_PLAYWRIGHT_MODULE to an existing Playwright Node package if needed.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { control } from './lib.mjs';
import { installAudioProbe, beginAudioObservation, assertSynthesizedAudio } from './audio.mjs';
import m6, { assertTouchDirections } from './m6.mjs';

const { chromium } = createRequire(import.meta.url)(process.env.SPARK_PLAYWRIGHT_MODULE || 'playwright');

test('M6 controls use the browser accessible name of the selected button', async t => {
  const options = { headless: true, chromiumSandbox: true };
  if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH) {
    options.executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
  }
  const browser = await chromium.launch(options);
  try {
    const context = await browser.newContext({ offline: true });
    const page = await context.newPage(), g = { page };
    const fixtures = [
      ['aria-labelledby with no button text', '<span id="play-label">Play classic</span><button id="start-classic" aria-labelledby="play-label"></button>', true],
      ['existing explicit aria-label', '<button id="start-classic" aria-label="Play classic">Start</button>', true],
      ['button text accessible name', '<button id="start-classic">Play classic</button>', true],
      ['unnamed button', '<button id="start-classic"></button>', false],
      ['decorative Play text is not an accessible name', '<button id="start-classic"><span aria-hidden="true">Play</span></button>', false],
      ['aria-labelledby overrides matching aria-label and text', '<span id="stop-label">Stop</span><button id="start-classic" aria-labelledby="stop-label" aria-label="Play">Play</button>', false],
      ['another named button cannot satisfy the selected unnamed button', '<button id="other">Play</button><button id="start-classic"></button>', false],
    ];
    for (const [label, markup, pass] of fixtures) await t.test(label, async () => {
      await page.setContent('<style>button { width: 60px; height: 48px; }</style><div id="overlay">' + markup + '</div>');
      const check = control(g, '#start-classic', { phase: 'title', name: /Play/i });
      if (pass) {
        const result = await check;
        assert.equal(result.tag, 'button');
        assert.equal(result.inOverlay, true);
      } else await assert.rejects(check, /computed accessible name/);
    });
  } finally { await browser.close(); }
});

test('M6 audio observes native signal and effect operations after trusted input', async t => {
  const options = { headless: true, chromiumSandbox: true };
  if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH) options.executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
  const browser = await chromium.launch(options);
  try {
    const fixtures = [
      ['oscillator synthesis', 'oscillator', true],
      ['generated buffer synthesis', 'buffer', true],
      ['reusing an existing oscillator with a gain envelope', 'reused', true],
      ['lastSfx labels without synthesis', 'labels', false],
      ['lastSfx labels over an unchanged background tone', 'background-labels', false],
      ['an empty buffer source connected to speakers', 'empty-buffer', false],
      ['a sounding source with no route to speakers', 'disconnected', false],
      ['creating a context before user input', 'eager-context', false],
      ['a synthetic click is not a trusted gesture', 'synthetic-click', false],
    ];
    for (const [label, mode, accepted] of fixtures) await t.test(label, async () => {
      const context = await browser.newContext({ offline: true });
      try {
        const page = await context.newPage(), g = { page };
        await page.setContent('<button id="start">Start</button>');
        await page.evaluate(installAudioProbe);
        await page.evaluate(mode => {
          const fixture = window.audioFixture = { ready: false, lastSfx: null };
          if (mode === 'eager-context') fixture.context = new AudioContext();
          document.querySelector('#start').addEventListener('click', async () => {
            const ctx = fixture.context ||= new AudioContext();
            await ctx.resume();
            const gain = ctx.createGain();
            gain.gain.value = mode === 'background-labels' ? 0.1 : 0;
            gain.connect(ctx.destination);
            if (mode === 'reused' || mode === 'background-labels') {
              fixture.source = ctx.createOscillator();
              fixture.source.connect(gain);
              fixture.source.start();
            }
            fixture.effect = () => {
              fixture.lastSfx = 'bit';
              if (mode === 'labels' || mode === 'background-labels') return;
              const now = ctx.currentTime;
              gain.gain.setValueAtTime(0.1, now);
              if (mode === 'reused') {
                gain.gain.linearRampToValueAtTime(0, now + 0.12);
                return;
              }
              let source;
              if (mode === 'buffer' || mode === 'empty-buffer') {
                source = ctx.createBufferSource();
                source.buffer = ctx.createBuffer(1, Math.ceil(ctx.sampleRate * 0.12), ctx.sampleRate);
                if (mode === 'buffer') {
                  const samples = source.buffer.getChannelData(0);
                  for (let i = 0; i < samples.length; i++) samples[i] = Math.sin(i * 2 * Math.PI * 440 / ctx.sampleRate);
                }
              } else {
                source = ctx.createOscillator();
                source.frequency.value = 660;
              }
              source.connect(mode === 'disconnected' ? ctx.createGain() : gain);
              source.start();
              source.stop(now + 0.12);
            };
            fixture.ready = true;
          });
        }, mode);
        if (mode === 'synthetic-click') await page.evaluate(() => document.querySelector('#start').click());
        else await page.click('#start');
        await page.waitForFunction(() => window.audioFixture.ready);
        if (mode === 'background-labels') await page.waitForTimeout(100);
        const before = await beginAudioObservation(g);
        await page.evaluate(() => window.audioFixture.effect());
        assert.equal(await page.evaluate(() => window.audioFixture.lastSfx), 'bit', 'every fixture reports the expected label');
        const check = assertSynthesizedAudio(g, before, 'bit', accepted ? 1000 : 250);
        if (accepted) {
          const evidence = await check;
          assert.ok(evidence.peak > 0);
          assert.ok(evidence.commands > before.commands);
        } else {
          await assert.rejects(check, mode === 'eager-context' || mode === 'synthetic-click'
            ? /before a trusted user gesture/ : /must produce native Web Audio output/);
        }
      } finally { await context.close(); }
    });
  } finally { await browser.close(); }
});

test('M6 mute criterion exercises both desktop click and phone tap', async t => {
  const options = { headless: true, chromiumSandbox: true };
  if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH) options.executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
  const browser = await chromium.launch(options);
  try {
    for (const mode of ['working', 'ignore-desktop', 'ignore-phone']) await t.test(mode, async () => {
      const contexts = [];
      const fixture = { async open({ context: settings = {} } = {}) {
        const context = await browser.newContext(settings);
        contexts.push(context);
        // A fulfilled local fixture supplies a normal storage origin. No
        // request reaches a DNS server or network service.
        await context.route('**/*', route => route.fulfill({ contentType: 'text/html', body: `<!doctype html>
          <meta name="viewport" content="width=device-width, initial-scale=1">
          <button id="mute" style="width:60px;height:48px" aria-pressed="false">Mute</button>
          <script>
          let muted = localStorage.getItem('sparkrun.muted') === '1';
          const button = document.querySelector('#mute');
          const sync = () => button.setAttribute('aria-pressed', String(muted));
          const toggle = () => { muted = !muted; localStorage.setItem('sparkrun.muted', muted ? '1' : '0'); sync(); };
          window.SparkRun = { getState: () => ({ audio: { muted } }), reset: () => ({ audio: { muted } }) };
          addEventListener('keydown', event => { if (event.code === 'KeyM') toggle(); });
          button.addEventListener('click', () => {
            const phone = matchMedia('(pointer: coarse)').matches;
            if (${JSON.stringify(mode)} === (phone ? 'ignore-phone' : 'ignore-desktop')) return;
            toggle();
          });
          sync();
          </script>` }));
        const page = await context.newPage();
        await page.goto('http://spark-mute.test/');
        return { page,
          reset: () => page.evaluate(() => window.SparkRun.reset()),
          state: () => page.evaluate(() => window.SparkRun.getState()),
          reload: async () => { await page.reload(); await page.waitForFunction(() => window.SparkRun); },
        };
      } };
      try {
        const check = m6.find(row => row.id === 'AC-6.4').run(fixture);
        if (mode === 'working') await check;
        else await assert.rejects(check, new RegExp((mode === 'ignore-phone' ? 'phone' : 'desktop') + ' audio.muted after'));
      } finally { await Promise.all(contexts.map(context => context.close())); }
    });
  } finally { await browser.close(); }
});

test('M6 taps every direction and rejects each individually inert d-pad button', async t => {
  const options = { headless: true, chromiumSandbox: true };
  if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH) options.executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
  const browser = await chromium.launch(options);
  try {
    const fixtures = [
      ['buffered direction controls', null, false],
      ['immediately applied direction controls', null, true],
      ...['up', 'down', 'left', 'right'].map(dir => ['inert ' + dir + ' button', dir, false]),
    ];
    for (const [label, ignored, immediate] of fixtures) await t.test(label, async () => {
      const context = await browser.newContext({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });
      try {
        const page = await context.newPage();
        await page.setContent('<meta name="viewport" content="width=device-width, initial-scale=1">' +
          '<style>button { width: 60px; height: 48px; }</style><div id="dpad">' +
          ['up', 'down', 'left', 'right'].map(dir => `<button data-dir="${dir}" aria-label="${dir}">${dir}</button>`).join('') + '</div>');
        await page.evaluate(({ ignored, immediate }) => {
          window.touchFixture = { player: { dir: 'left', nextDir: null }, taps: [] };
          for (const button of document.querySelectorAll('#dpad button')) button.addEventListener('pointerdown', event => {
            if (!event.isTrusted) throw new Error('test must send a real browser tap');
            const dir = button.dataset.dir;
            window.touchFixture.taps.push(dir);
            if (dir !== ignored) window.touchFixture.player[immediate ? 'dir' : 'nextDir'] = dir;
          });
        }, { ignored, immediate });
        const g = { page,
          dbg: async (name, x, y, dir) => {
            assert.equal(name, 'setPlayer');
            await page.evaluate(({ x, y, dir }) => { window.touchFixture.player = { x, y, dir, nextDir: null }; }, { x, y, dir });
          },
          input: dir => page.evaluate(dir => { window.touchFixture.player.nextDir = dir; }, dir),
          state: () => page.evaluate(() => ({ player: window.touchFixture.player })),
        };
        const check = assertTouchDirections(g);
        if (ignored) await assert.rejects(check, new RegExp("d-pad's " + ignored + ' button must set'));
        else {
          await check;
          assert.deepEqual(await page.evaluate(() => window.touchFixture.taps), ['up', 'down', 'left', 'right']);
        }
      } finally { await context.close(); }
    });
  } finally { await browser.close(); }
});
