import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import { deriveStages, fixtureRoot, fromCanonical, TOTALS } from './generate.mjs';

const source = readFileSync(path.join(fixtureRoot, 'spec/SPEC.md'), 'utf8');
const maze = readFileSync(path.join(fixtureRoot, 'spec/maze.txt'), 'utf8');
const provenance = JSON.parse(readFileSync(path.join(fixtureRoot, 'PROVENANCE.json'), 'utf8'));
const generated = fromCanonical();
const acLines = text => text.split('\n').filter(line => /^- \*\*AC-\d+\.\d+\*\*/.test(line));
const sha = text => createHash('sha256').update(text).digest('hex');

test('all original criteria are byte-identical, cumulative and never exposed early', () => {
  for (let stage = 1; stage <= 6; stage++) {
    const text = generated.get(`M${stage}/spec/SPEC.md`);
    const expected = acLines(source).filter(line => Number(line.match(/AC-(\d+)\./)[1]) <= stage);
    assert.deepEqual(acLines(text), expected);
    assert.equal(expected.length, TOTALS[stage - 1]);
    assert(!new RegExp(`### M[${stage + 1}-9] `).test(text));
  }
});

test('foundation contains all public signatures and exact state schema without future gameplay rules', () => {
  const text = generated.get('M1/spec/SPEC.md');
  for (const name of ['reset(options?)', 'step(n = 1)', 'input(dir)', 'key(code)', 'getState()',
    'debug.setPlayer(tileX, tileY, dir)', 'debug.setDrone(name, props)', 'debug.setMode(mode)',
    'debug.eatBits(n)', 'debug.setScore(n)', 'debug.setFlags(flags)', 'debug.kill()']) assert(text.includes('`' + name + '`'), name);
  const state = source.slice(source.indexOf('State returned by `getState()`'), source.indexOf('## 7. Game rules'));
  assert(text.includes(state.trimEnd()));
  for (const title of ['### 5.5 Movement', '### 5.6 Spark', '### 7.2 Collecting', '### 7.3 Drone',
    '### 7.4 Targets', '### 7.5 Drone decision', '### 7.7 Collisions', '### 7.8 Overload',
    '### 7.9 Bonus', '### 9.4 Audio', '### M2']) assert(!text.includes(title), title);
  assert(text.includes('Future gameplay is outside this stage.'));
  assert(text.includes('Render the actual initial maze, collectibles, Spark and four drones'));
  assert(text.length < 18000, `Foundation grew to ${text.length} characters`);
});

test('every stage retains exact visual identity for a real initial canvas scene', () => {
  const visual = source.slice(source.indexOf('## 4. Visual identity'), source.indexOf('## 5. World model')).trimEnd();
  for (let stage = 1; stage <= 6; stage++) assert(generated.get(`M${stage}/spec/SPEC.md`).includes(visual));
});

test('exact maze, starting positions, timers, reset and DOM rules survive foundation slicing', () => {
  const text = generated.get('M1/spec/SPEC.md');
  assert(text.includes(maze.trimEnd()));
  for (const line of source.split('\n').filter(line =>
    /^(\| Spark |\| hunter |\| scout |\| pincer |\| drifter |\| `reset\(|\| `step\(|\| `getState\(|\| `debug.setScore\(|\| `debug.setFlags\(|\| `title` |\| `ready` |\| `#)/.test(line))) assert(text.includes(line), line);
  assert(text.includes('at most 10 per frame'));
  assert(text.includes('only `SparkRun.step()` advances it'));
});

test('manifests pin source, scoped oracle matrix and immutable previous-stage handoff', () => {
  for (let stage = 1; stage <= 6; stage++) {
    const manifest = JSON.parse(generated.get(`M${stage}/stage.json`));
    assert.equal(manifest.canonical_spec_sha256, sha(source));
    assert.equal(manifest.spec_sha256, sha(generated.get(`M${stage}/spec/SPEC.md`)));
    assert.equal(manifest.maze_sha256, sha(maze));
    assert.equal(generated.get(`M${stage}/spec/maze.txt`), maze);
    assert.equal(manifest.expected_tests, TOTALS[stage - 1]);
    assert.deepEqual(manifest.verifier_scope_arguments, ['--milestones', Array.from({ length: stage }, (_, i) => `M${i + 1}`).join(',')]);
    assert.equal(manifest.previous_stage, stage === 1 ? null : `../M${stage - 1}/stage.json`);
    assert.equal(manifest.upstream.commit, 'cd4baee43c8ce6149dad16d0c0aab8b2bd151f60');
    assert(manifest.source_fragments.every(fragment => fragment.sha256.length === 64 && fragment.start_line > 0));
  }
});

test('later stages retain all earlier criteria and final stage contains every canonical normative section', () => {
  const final = generated.get('M6/spec/SPEC.md');
  for (const line of source.split('\n').filter(line => line.startsWith('- **A') || line.startsWith('- **N') || line.startsWith('| '))) assert(final.includes(line), line);
  assert.deepEqual(acLines(final), acLines(source));
  for (const name of generated.keys()) assert(!/\.(js|html|css)$/.test(name), `Unexpected implementation file: ${name}`);
});

test('canonical criteria edits propagate exactly; missing sections fail closed', () => {
  const revised = source.replace('within 2 s, and makes', 'within 3 s, and makes');
  const next = deriveStages(revised, maze, provenance);
  assert(next.get('M1/spec/SPEC.md').includes('within 3 s, and makes'));
  assert.notEqual(JSON.parse(next.get('M1/stage.json')).canonical_spec_sha256, sha(source));
  assert.throws(() => deriveStages(source.replace('### 5.7 Starting positions', '### 5.7 Removed'), maze, provenance), /Missing canonical section/);
});
