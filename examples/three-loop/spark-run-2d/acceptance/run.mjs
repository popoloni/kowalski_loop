// Operator-owned classic 2D verifier. Defaults to the full frozen matrix;
// an explicit cumulative prefix runs only that milestone's prerequisites.
import { createRequire } from 'node:module';
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { fileURLToPath, pathToFileURL } from 'node:url';
import path from 'node:path';
import { makeHarness, Fail, PHONE } from './lib.mjs';
import m1 from './m1.mjs'; import m2 from './m2.mjs'; import m3 from './m3.mjs';
import m4 from './m4.mjs'; import m5 from './m5.mjs'; import m6 from './m6.mjs';
import visual from './visual.mjs';

export const SUITE = { M1: m1, M2: m2, M3: m3, M4: m4, M5: m5, M6: [...m6, ...visual] };
export const TESTS = Object.entries(SUITE).flatMap(([milestone, tests]) => tests.map(test => ({ ...test, milestone })));

const sha = data => createHash('sha256').update(data).digest('hex');
const descriptions = TESTS.map(({ id, milestone, cls, title }) => ({ id, milestone, cls, title }));
if (TESTS.length !== 84 || new Set(TESTS.map(test => test.id)).size !== 84) throw new Error('Frozen matrix must have 84 unique tests');

export function selectMilestones(value) {
  const all = Object.keys(SUITE);
  if (value === undefined) return all;
  const selected = value.split(',');
  if (!selected.length || selected.length > all.length || selected.some((name, index) => name !== all[index])) {
    throw new Error('--milestones must be an ordered cumulative prefix: M1 or M1,M2 ... M1,M2,M3,M4,M5,M6');
  }
  return selected;
}

function argumentsOf(argv) {
  const values = {};
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === '--list') { values.list = true; continue; }
    if (!['--game', '--out', '--evidence', '--milestones'].includes(argv[i]) || !argv[i + 1] || argv[i + 1].startsWith('--')) {
      throw new Error('Usage: run.mjs --game DIR --out REPORT --evidence DIR [--milestones M1,...]; or --list [--milestones M1,...] [--out REPORT]');
    }
    if (Object.hasOwn(values, argv[i].slice(2))) throw new Error('Repeated option: ' + argv[i]);
    values[argv[i].slice(2)] = argv[++i];
  }
  if (!values.list && (!values.game || !values.out || !values.evidence)) throw new Error('game/out/evidence are required');
  return values;
}

function writeJson(filename, value) {
  mkdirSync(path.dirname(filename), { recursive: true });
  writeFileSync(filename, JSON.stringify(value, null, 2));
}

function treeDigest(directory) {
  const hash = createHash('sha256');
  function visit(base, relative = '') {
    for (const name of readdirSync(base).sort()) {
      if (['.git', 'node_modules', '__pycache__', '.pytest_cache'].includes(name)) continue;
      const file = path.join(base, name), rel = path.join(relative, name), stat = statSync(file);
      if (stat.isDirectory()) visit(file, rel);
      else if (stat.isFile()) { hash.update(rel); hash.update(readFileSync(file)); }
    }
  }
  visit(directory);
  return hash.digest('hex');
}

// These captures describe the page even if the simulation hook is missing.
// They never change acceptance rows or stand in for the four visual criteria.
export async function captureDiagnostics(facade, gameDir, evidenceDir, report) {
  report.diagnostic_screenshots = [];
  for (const [label, options] of [
    ['desktop', { viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 }],
    ['phone', { ...PHONE, deviceScaleFactor: 1 }],
  ]) {
    let context;
    const record = { label, acceptance_evidence: false, status: 'failed', errors: [] };
    try {
      context = await facade.newContext(options);
      const page = await context.newPage();
      page.on('pageerror', error => { if (record.errors.length < 3) record.errors.push(String(error.message || error).slice(0, 300)); });
      try {
        await page.goto(pathToFileURL(path.join(gameDir, 'index.html')).href, { waitUntil: 'domcontentloaded', timeout: 3000 });
      } catch (error) {
        record.navigation_error = String(error.message || error).split('\n')[0].slice(0, 300);
      }
      await page.waitForTimeout(100);
      const filename = 'diagnostic-' + label + '.png', destination = path.join(evidenceDir, filename);
      await page.screenshot({ path: destination, fullPage: false, timeout: 3000 });
      Object.assign(record, { status: 'captured', filename, sha256: sha(readFileSync(destination)),
        viewport: page.viewportSize(), captured_at: new Date().toISOString() });
    } catch (error) {
      record.error = String(error.message || error).split('\n')[0].slice(0, 300);
    } finally {
      if (context) await context.close().catch(() => {});
    }
    report.diagnostic_screenshots.push(record);
  }
}

export async function main(argv = process.argv.slice(2)) {
  const args = argumentsOf(argv);
  const milestones = selectMilestones(args.milestones);
  const selected = TESTS.filter(test => milestones.includes(test.milestone));
  const selectedDescriptions = descriptions.filter(test => milestones.includes(test.milestone));
  const matrixSha = sha(JSON.stringify(selectedDescriptions));
  if (args.list) {
    const matrix = { version: 'spark-classic-2d-v1', total: selected.length, milestones, tests: selectedDescriptions,
      matrix_sha256: matrixSha, full_matrix_sha256: sha(JSON.stringify(descriptions)) };
    if (args.out) writeJson(path.resolve(args.out), matrix);
    else process.stdout.write(JSON.stringify(matrix, null, 2) + '\n');
    return 0;
  }
  const gameDir = path.resolve(args.game), out = path.resolve(args.out), evidenceDir = path.resolve(args.evidence);
  mkdirSync(evidenceDir, { recursive: true });
  const report = { version: 'spark-classic-2d-v1', gameDir, milestones,
    matrix_sha256: matrixSha, full_matrix_sha256: sha(JSON.stringify(descriptions)), results: [], screenshots: [],
    diagnostic_screenshots: [], automatic_acceptance_scope: milestones,
    human_visual_review: { status: 'pending', automatic_tests_do_not_complete_human_review: true },
    model_inference: false, started_at: new Date().toISOString() };
  let browser, infrastructureError = null;
  const contexts = new Set();
  try {
    report.workspace_sha256 = treeDigest(gameDir);
    if (!existsSync(path.join(gameDir, 'index.html'))) {
      infrastructureError = 'Game prerequisite missing: index.html; no browser test can accept an absent game';
    } else {
      const { chromium } = createRequire(import.meta.url)('playwright');
      const options = { headless: true, chromiumSandbox: true, args: ['--disable-accelerated-2d-canvas'] };
      if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH) options.executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;
      browser = await chromium.launch(options);
      report.browser_version = browser.version();
      report.chromium_sandbox_requested = true;
    }
  } catch (error) {
    infrastructureError = 'Verifier setup failed: ' + String(error.message || error).slice(0, 600);
  }
  // Keep the upstream harness and its 80 tests unchanged. The facade owns every
  // context, including contexts whose open() fails before returning a handle.
  const facade = { async newContext(options) {
    const ctx = await browser.newContext({ ...options, serviceWorkers: 'block', acceptDownloads: false, offline: true });
    contexts.add(ctx); ctx.on('close', () => contexts.delete(ctx));
    await ctx.route('**/*', route => {
      const url = route.request().url();
      return /^(file|data|blob|about):/.test(url) ? route.continue() : route.abort();
    });
    return ctx;
  } };
  const harness = makeHarness(facade, gameDir);
  try {
    if (browser) {
      await captureDiagnostics(facade, gameDir, evidenceDir, report);
      writeJson(path.join(evidenceDir, 'report.json'), report);
    } else {
      report.diagnostic_capture_unavailable = infrastructureError;
    }
    for (const test of selected) {
      const opened = [], started = Date.now();
      let pass = false, message = '', timer;
      const t = { gameDir,
        open: async options => { const g = await harness.open(options); opened.push(g); return g; },
        capture: async (g, name, pixels = null) => {
          const filename = test.id + '-' + name.replace(/[^a-z0-9_.-]/gi, '_') + '.png';
          const destination = path.join(evidenceDir, filename);
          await g.page.screenshot({ path: destination, fullPage: false, timeout: 5000 });
          report.screenshots.push({ test_id: test.id, filename, sha256: sha(readFileSync(destination)),
            viewport: g.page.viewportSize(), pixels, captured_at: new Date().toISOString() });
        },
      };
      try {
        if (infrastructureError) throw new Fail(infrastructureError);
        const limit = test.timeout || 60000;
        await Promise.race([test.run(t), new Promise((_, reject) => {
          timer = setTimeout(() => reject(new Fail(`timed out after ${limit / 1000} s`)), limit);
        })]);
        const errors = opened.flatMap(g => g.errors);
        if (errors.length) throw new Fail('page errors: ' + errors.slice(0, 3).join(' | '));
        const external = opened.flatMap(g => g.requests).filter(url => !/^(file|data|blob|about):/.test(url));
        if (external.length) throw new Fail('non-local requests attempted: ' + external.slice(0, 3).join(', '));
        pass = true;
      } catch (error) {
        message = error instanceof Fail ? error.message : `test crashed: ${String(error.message || error).split('\n')[0]}`;
        const errors = opened.flatMap(g => g.errors);
        if (errors.length) message += ' (page errors: ' + errors.slice(0, 2).join(' | ') + ')';
      } finally {
        clearTimeout(timer);
        await Promise.allSettled([...contexts].map(ctx => ctx.close()));
      }
      report.results.push({ id: test.id, milestone: test.milestone, cls: test.cls, title: test.title,
        pass, message: message.slice(0, 600), ms: Date.now() - started });
      process.stderr.write(`${pass ? 'PASS' : 'FAIL'} ${test.id} ${test.title}${pass ? '' : ' — ' + message.slice(0, 160)}\n`);
      // Retain progressive evidence if an outer verifier timeout interrupts us.
      writeJson(path.join(evidenceDir, 'report.json'), report);
    }
  } finally {
    if (browser) await browser.close();
  }
  report.summary = { total: report.results.length, passed: report.results.filter(result => result.pass).length };
  report.summary.failed = report.summary.total - report.summary.passed;
  report.automatic_acceptance = report.summary.passed === selected.length;
  report.finished_at = new Date().toISOString();
  if (infrastructureError) report.setup_failure = infrastructureError;
  const workspaceAfter = treeDigest(gameDir);
  if (workspaceAfter !== report.workspace_sha256) {
    for (const row of report.results) { row.pass = false; row.message = 'Verifier observed candidate files changing during acceptance'; }
    report.summary.passed = 0; report.summary.failed = selected.length; report.automatic_acceptance = false;
    report.workspace_changed_during_verification = true;
  }
  writeJson(path.join(evidenceDir, 'report.json'), report);
  writeJson(out, report);
  process.stderr.write(`${report.summary.passed}/${report.summary.total} passed; human visual review pending\n`);
  return report.automatic_acceptance ? 0 : 1;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().then(code => { process.exitCode = code; }).catch(error => {
    process.stderr.write('Verifier error: ' + String(error.message || error) + '\n'); process.exitCode = 2;
  });
}
