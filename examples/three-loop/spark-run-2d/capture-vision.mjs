// Capture the candidate's real browser output for a separate native vision check.
// This does not change or replace any of the frozen browser acceptance criteria.
import { createRequire } from 'node:module';
import { createHash } from 'node:crypto';
import { existsSync, lstatSync, mkdirSync, readFileSync, readdirSync, realpathSync, writeFileSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import path from 'node:path';

const STAGES = ['M1', 'M2', 'M3', 'M4', 'M5', 'M6'];
const PHASES = ['title', 'ready', 'playing', 'paused', 'dying', 'levelComplete', 'gameOver'];
const IGNORE = new Set(['.git', 'node_modules', '__pycache__', '.pytest_cache']);
const MAX_IMAGE_BYTES = 2 * 1024 * 1024;
const sha = data => createHash('sha256').update(data).digest('hex');
const brief = error => String(error?.message || error).split('\n')[0].slice(0, 600);
const within = (root, child) => {
  const relative = path.relative(root, child);
  return relative === '' || (!relative.startsWith('..' + path.sep) && relative !== '..' && !path.isAbsolute(relative));
};

export function argumentsOf(argv) {
  const args = {};
  for (let index = 0; index < argv.length; index++) {
    const option = argv[index];
    if (option === '--negative-control') {
      if (args.negative_control) throw new Error('Repeated option: ' + option);
      args.negative_control = true;
      continue;
    }
    if (!['--game', '--out', '--stage'].includes(option) || !argv[index + 1] || argv[index + 1].startsWith('--')) {
      throw new Error('Usage: capture-vision.mjs --game DIR --out NEW_OR_EMPTY_DIR --stage M1..M6 [--negative-control]');
    }
    const name = option.slice(2);
    if (Object.hasOwn(args, name)) throw new Error('Repeated option: ' + option);
    args[name] = argv[++index];
  }
  if (!args.game || !args.out || !STAGES.includes(args.stage)) throw new Error('game, out and a valid stage M1..M6 are required');
  return args;
}

export function treeDigest(directory) {
  // Same relative-name/byte ordering and ignore set as acceptance/run.mjs.
  const hash = createHash('sha256');
  function visit(base, relative = '') {
    for (const name of readdirSync(base).sort()) {
      if (IGNORE.has(name)) continue;
      const file = path.join(base, name), rel = path.join(relative, name), stat = lstatSync(file);
      if (stat.isDirectory()) visit(file, rel);
      else if (stat.isFile()) { hash.update(rel); hash.update(readFileSync(file)); }
      else throw new Error('Candidate contains a non-regular entry: ' + rel);
    }
  }
  visit(directory);
  return hash.digest('hex');
}

export function pngMetadata(data) {
  const signature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  if (data.length < 33 || !data.subarray(0, 8).equals(signature) || data.toString('ascii', 12, 16) !== 'IHDR') {
    throw new Error('Screenshot is not a PNG with an IHDR header');
  }
  const width = data.readUInt32BE(16), height = data.readUInt32BE(20);
  if (!width || !height || width > 1024 || height > 1024 || data.length > MAX_IMAGE_BYTES) {
    throw new Error('Screenshot exceeds the native vision contract: 1024 pixels per side, 2 MiB maximum');
  }
  return { sha256: sha(data), bytes: data.length, width, height };
}

function safeUrl(value) {
  try {
    const url = new URL(value);
    if (['data:', 'blob:'].includes(url.protocol)) return url.protocol;
    url.username = ''; url.password = ''; url.search = ''; url.hash = '';
    return url.href.slice(0, 1200);
  } catch { return 'invalid-url'; }
}

async function observePhase(page) {
  const value = await page.evaluate(() => {
    if (!globalThis.SparkRun || typeof globalThis.SparkRun.getState !== 'function') return null;
    const state = globalThis.SparkRun.getState();
    return state && typeof state.phase === 'string' ? state.phase : null;
  });
  return PHASES.includes(value) ? value : null;
}

export async function capture(args, { chromium: suppliedChromium = null } = {}) {
  if (!STAGES.includes(args.stage)) throw new Error('A valid stage M1..M6 is required');
  const gameDir = realpathSync(path.resolve(args.game));
  if (!lstatSync(gameDir).isDirectory()) throw new Error('Game path must be a directory');
  const requestedOut = path.resolve(args.out);
  if (existsSync(requestedOut) && (!lstatSync(requestedOut).isDirectory() || readdirSync(requestedOut).length)) {
    throw new Error('Capture output must be a new or empty regular directory');
  }
  let existingParent = requestedOut;
  while (!existsSync(existingParent)) existingParent = path.dirname(existingParent);
  const out = path.resolve(realpathSync(existingParent), path.relative(existingParent, requestedOut));
  if (within(gameDir, out)) throw new Error('Capture output must be outside the candidate tree');
  mkdirSync(out, { recursive: true });
  const report = {
    protocol: 'spark-vision-capture-v1', stage: args.stage,
    capture_scope: 'foundation-title-and-after-enter',
    coverage_note: 'These four real-input captures cover the initial title and post-Enter scene only, including for stages M2-M6. They do not prove later gameplay, audio, timing or accessibility behaviour.',
    gameDir, started_at: new Date().toISOString(), capture_status: 'in_progress',
    model_inference: false, visual_review: { mode: 'automated_native', status: 'not_evaluated', human_review_required: false },
    images: [], contexts: [], errors: [],
  };
  const save = () => writeFileSync(path.join(out, 'manifest.json'), JSON.stringify(report, null, 2) + '\n');
  let browser;
  try {
    report.workspace_sha256 = treeDigest(gameDir);
    const entry = path.join(gameDir, 'index.html');
    if (!existsSync(entry) || !lstatSync(entry).isFile()) throw new Error('Candidate index.html is missing or not a regular file');
    const chromium = suppliedChromium || createRequire(import.meta.url)('playwright').chromium;
    const launchOptions = { headless: true, chromiumSandbox: true, args: ['--disable-accelerated-2d-canvas', '--disable-dev-shm-usage'] };
    if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH) launchOptions.executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
    browser = await chromium.launch(launchOptions);
    report.browser_version = browser.version();
    report.chromium_sandbox_requested = true;
    save();
    for (const [label, options] of [
      ['desktop', { viewport: { width: 1024, height: 768 }, deviceScaleFactor: 1 }],
      ['phone', { viewport: { width: 390, height: 844 }, deviceScaleFactor: 1, hasTouch: true, isMobile: true }],
    ]) {
      let context;
      const evidence = { label, viewport: options.viewport, errors: [], requests: [], blocked_requests: [], request_failures: [] };
      report.contexts.push(evidence);
      const recordError = (kind, error) => {
        if (evidence.errors.length < 20) evidence.errors.push({ kind, message: brief(error) });
      };
      try {
        context = await browser.newContext({ ...options, offline: true, serviceWorkers: 'block', acceptDownloads: false });
        await context.route('**/*', route => {
          const value = route.request().url();
          let allowed = /^(data|blob|about):/.test(value);
          if (value.startsWith('file:')) {
            try { allowed = within(gameDir, realpathSync(fileURLToPath(value))); } catch { allowed = false; }
          }
          if (!allowed) {
            if (evidence.blocked_requests.length < 100) evidence.blocked_requests.push(safeUrl(value));
            recordError('blocked_request', 'Request outside the offline candidate was refused: ' + safeUrl(value));
          }
          return allowed ? route.continue() : route.abort();
        });
        const page = await context.newPage();
        page.on('pageerror', error => recordError('pageerror', error));
        page.on('console', message => { if (message.type() === 'error') recordError('console.error', message.text()); });
        page.on('request', request => { if (evidence.requests.length < 100) evidence.requests.push(safeUrl(request.url())); });
        page.on('requestfailed', request => {
          if (evidence.request_failures.length < 100) evidence.request_failures.push({ url: safeUrl(request.url()), error: brief(request.failure()?.errorText || 'request failed') });
          recordError('requestfailed', safeUrl(request.url()) + ': ' + (request.failure()?.errorText || 'request failed'));
        });
        await page.goto(pathToFileURL(entry).href, { waitUntil: 'domcontentloaded', timeout: 5000 });
        await page.waitForTimeout(100);
        for (const phase of ['title', 'playing']) {
          if (phase === 'playing') {
            await page.keyboard.press('Enter');
            await page.waitForTimeout(3200);
          }
          const phaseObserved = await observePhase(page);
          const id = label + '-' + phase, filename = id + '.png', destination = path.join(out, filename);
          await page.screenshot({ path: destination, fullPage: false, timeout: 5000 });
          const metadata = pngMetadata(readFileSync(destination));
          if (metadata.width !== options.viewport.width || metadata.height !== options.viewport.height) {
            throw new Error('Screenshot dimensions do not match the fixed viewport');
          }
          report.images.push({ id, label: id, filename, ...metadata, viewport: page.viewportSize(),
            phase_requested: phase, phase_observed: phaseObserved, captured_at: new Date().toISOString(), url: safeUrl(page.url()) });
          save();
        }
      } catch (error) {
        recordError('capture_error', error);
      } finally {
        if (context) await context.close().catch(error => recordError('context_close', error));
        save();
      }
    }
    if (args.negative_control) {
      let context;
      try {
        const viewport = { width: 1024, height: 768 };
        context = await browser.newContext({ viewport, deviceScaleFactor: 1, offline: true,
          serviceWorkers: 'block', acceptDownloads: false });
        await context.route('**/*', route => route.abort());
        const page = await context.newPage();
        await page.goto('about:blank', { waitUntil: 'domcontentloaded', timeout: 5000 });
        const filename = 'negative-control.png', destination = path.join(out, filename);
        await page.screenshot({ path: destination, fullPage: false, timeout: 5000 });
        const metadata = pngMetadata(readFileSync(destination));
        if (metadata.width !== viewport.width || metadata.height !== viewport.height) {
          throw new Error('Negative-control screenshot dimensions do not match the fixed viewport');
        }
        // Use the ordinary expected-scene label when asking the vision model;
        // the negative-control identity and expected verdict are audit metadata.
        report.negative_control = { id: 'negative-control', label: 'desktop-playing', filename,
          ...metadata, viewport, url: 'about:blank', kind: 'blank-page', candidate_image: false,
          expected_visual_status: 'automated_visual_fail', captured_at: new Date().toISOString() };
      } catch (error) {
        report.errors.push({ kind: 'negative_control_capture', message: brief(error) });
      } finally {
        if (context) await context.close().catch(error => report.errors.push({ kind: 'negative_control_close', message: brief(error) }));
        save();
      }
    }
  } catch (error) {
    report.errors.push({ kind: 'capture_error', message: brief(error) });
  } finally {
    if (browser) await browser.close().catch(error => report.errors.push({ kind: 'browser_close', message: brief(error) }));
    try {
      report.workspace_sha256_after = treeDigest(gameDir);
      report.workspace_changed_during_capture = report.workspace_sha256_after !== report.workspace_sha256;
      if (report.workspace_changed_during_capture) report.errors.push({ kind: 'integrity', message: 'Candidate files changed during capture' });
    } catch (error) { report.errors.push({ kind: 'integrity', message: brief(error) }); }
    if (report.images.length !== 4) report.errors.push({ kind: 'missing_images', message: 'Exactly four screenshots are required' });
    if (args.negative_control && !report.negative_control) report.errors.push({ kind: 'missing_negative_control', message: 'Requested negative-control screenshot is missing' });
    report.capture_status = report.errors.length || report.contexts.some(item => item.errors.length) ? 'failed' : 'complete';
    report.finished_at = new Date().toISOString();
    save();
  }
  return report;
}

export async function main(argv = process.argv.slice(2)) {
  const report = await capture(argumentsOf(argv));
  process.stdout.write(JSON.stringify({ capture_status: report.capture_status, stage: report.stage,
    images: report.images.length, workspace_sha256: report.workspace_sha256 }) + '\n');
  return report.capture_status === 'complete' ? 0 : 1;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().then(code => { process.exitCode = code; }).catch(error => {
    process.stderr.write('Vision capture failed: ' + brief(error) + '\n'); process.exitCode = 2;
  });
}
