#!/usr/bin/env node
/** Derive staged contracts from the operator-owned canonical specification. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
export const fixtureRoot = path.dirname(here);
export const TOTALS = [12, 24, 41, 52, 64, 84];
const digest = text => createHash('sha256').update(text).digest('hex');
const scopeNames = ['Foundation', 'Spark movement and collection', 'Drones and collisions',
  'Overload', 'Progression', 'Presentation, controls, audio and accessibility'];

export function deriveStages(source, maze, provenance) {
  const headings = [...source.matchAll(/^(#{2,3}) (.+)$/gm)];
  const byTitle = new Map(headings.map((h, index) => [h[2], { h, index }]));
  const sourceFragments = new Map();
  function fragment(id, text) {
    const start = source.indexOf(text);
    assert(start >= 0 && text.length, `Fragment ${id} must occur verbatim in the source`);
    const item = { id, start_line: source.slice(0, start).split('\n').length,
      line_count: text.trimEnd().split('\n').length, sha256: digest(text) };
    sourceFragments.set(id, item);
    return { id, text };
  }
  function section(title) {
    const entry = byTitle.get(title);
    assert(entry, `Missing canonical section: ${title}`);
    const { h, index } = entry;
    const next = headings.slice(index + 1).find(n => n[1].length <= h[1].length);
    return fragment(title, source.slice(h.index, next?.index ?? source.length).trimEnd() + '\n');
  }
  function line(id, startsWith) {
    const matches = source.split('\n').filter(value => value.startsWith(startsWith));
    assert.equal(matches.length, 1, `Expected one source line for ${id}`);
    return fragment(id, matches[0] + '\n');
  }
  const hook = section('6. Test hook contract').text;
  const hookRows = hook.split('\n').filter(value => value.startsWith('| `'));
  const hookStart = hook.indexOf('State returned by `getState()`');
  const hookState = fragment('6.state-and-field-types', hook.slice(hookStart));
  const hookRowsByStage = [
    ['reset(', 'step(', 'key(', 'getState(', 'debug.setScore(', 'debug.setFlags('],
    ['input(', 'debug.setPlayer(', 'debug.eatBits('],
    ['debug.setDrone(', 'debug.setMode(', 'debug.kill('],
  ];
  const phaseRows = section('7.1 Phases').text.split('\n').filter(value => value.startsWith('| `'));
  const phaseStage = { title: 1, ready: 1, playing: 1, paused: 6, dying: 3, levelComplete: 2, gameOver: 3 };
  const output = new Map();

  for (let stage = 1; stage <= 6; stage++) {
    const used = [];
    const pieces = [];
    function add(value) { used.push(value.id); pieces.push(value.text.trimEnd()); }
    function addSection(title) { add(section(title)); }
    const scope = Array.from({ length: stage }, (_, i) => `M${i + 1}`);
    pieces.push(`# SPARK RUN — ${scope.at(-1)} cumulative stage\n\n` +
      `This is the complete working specification for ${scope.join(', ')} only. ` +
      `The current addition is ${scopeNames[stage - 1]}. Preserve the previously accepted product; ` +
      `extend it rather than restarting it. The acceptance criteria below are unchanged from the canonical contract.\n\n` +
      `Implement the requirements of the current stage and keep earlier criteria passing. ` +
      `Future gameplay is outside this stage. Do not search for another specification or read outside the workspace. ` +
      `Section numbers are retained for traceability; references to a section absent here identify deferred behaviour, not a request to implement it.\n\n` +
      `Interface names and state fields are declared before all gameplay exists. Keep their types and reset values coherent. ` +
      `Deferred effects must not be fabricated as working features or accepted results. ` +
      `Real game state, DOM and clocks must satisfy this stage; do not detect tests or manufacture verifier output.`);
    if (stage === 1) pieces.push('Foundation scope: deliver the local page, complete public interface and state shape, ' +
      'exact map and starting positions, reset/options, deep-copy state, deterministic tick counter, ready timing, ' +
      'real-time title/start flow, required DOM and HUD updates. Movement, collection, drone AI, collisions, ' +
      'overload, bonus progression and sound synthesis are not implementation work in this stage. ' +
      'Render the actual initial maze, collectibles, Spark and four drones on the canvas from real simulation state, ' +
      'using the canonical visual identity below. A blank canvas or a separate fabricated scene is not a completed foundation. ' +
      'Static initial-scene rendering does not require movement or drone AI. ' +
      'The DOM contract declares controls and attributes now; interaction effects outside the title/start flow ' +
      'are introduced by later criteria. Public debug methods must be callable; only the active method rows ' +
      'below require their gameplay effects in this stage.');
    if (stage >= 2 && stage < 6) pieces.push('Shared API rows and numeric tables may mention deferred effects. ' +
      'Implement their effects only where the game-rule sections and cumulative criteria in this stage require them. ' +
      'Preserve all already accepted behaviour.');
    if (stage === 6) { addSection('1. Product summary'); addSection('2. Glossary'); }
    addSection('3. Architecture constraints');
    addSection('4. Visual identity (original)');
    if (stage >= 2) addSection('5. World model');
    else {
      pieces.push('## 5. World model');
      for (const title of ['5.1 Maze', '5.2 Coordinates', '5.7 Starting positions']) addSection(title);
    }
    if (stage >= 3) addSection('6. Test hook contract');
    else {
      pieces.push('## 6. Test hook contract');
      add(line('6.availability', '`window.SparkRun` must exist'));
      const activeRows = ['| Member | Behaviour |', '|---|---|'];
      const active = hookRowsByStage.slice(0, stage).flat();
      const deferred = [];
      for (const row of hookRows) {
        if (active.some(prefix => row.startsWith('| `' + prefix))) {
          const item = fragment('6.method.' + row.split('`')[1], row + '\n');
          used.push(item.id);
          activeRows.push(row);
        } else deferred.push(row.split('`')[1]);
      }
      pieces.push(activeRows.join('\n'));
      pieces.push('Also expose these callable interface signatures now; their gameplay effects are deferred ' +
        'until their rules and criteria are introduced: ' + deferred.map(name => '`' + name + '`').join(', ') + '.');
      add(hookState);
    }
    pieces.push('## 7. Game rules');
    if (stage === 6) addSection('7.1 Phases');
    else {
      const activePhases = ['### 7.1 Phases\n', '| Phase | Behaviour | Ends |', '|---|---|---|'];
      for (const row of phaseRows) {
        const phase = row.split('`')[1];
        if (phaseStage[phase] <= stage) {
          const item = fragment('7.1.phase.' + phase, row + '\n');
          used.push(item.id);
          activePhases.push(row);
        }
      }
      pieces.push(activePhases.join('\n'));
      pieces.push('Other phase names remain valid state-schema values; transitions not described here are deferred.');
    }
    if (stage >= 2) addSection('7.2 Collecting');
    if (stage >= 3) for (const title of ['7.3 Drone states and the dock', '7.4 Targets',
      '7.5 Drone decision rule', '7.6 Mode schedule', '7.7 Collisions']) addSection(title);
    if (stage >= 4) addSection('7.8 Overload');
    if (stage >= 5) for (const title of ['7.9 Bonus items', '7.10 Lives and extra life', '7.11 High score']) addSection(title);
    if (stage >= 2) {
      pieces.push('## 8. Tables');
      addSection('8.1 Speeds (tiles per second)');
      if (stage >= 3) addSection('8.2 Mode schedule (seconds; 60 ticks per second)');
      if (stage >= 4) addSection('8.3 Overload duration (ticks)');
      if (stage >= 3) addSection('8.4 Release thresholds (`bitsEaten`)');
      if (stage >= 5) for (const title of ['8.5 Bonus items', '8.6 Overdrive', '8.7 Scores']) addSection(title);
    }
    if (stage === 6) addSection('9. Presentation');
    else { pieces.push('## 9. Presentation'); addSection('9.1 Page and DOM contract'); }
    if (stage === 6) addSection('10. Non-functional requirements');
    else {
      pieces.push('## 10. Non-functional requirements');
      add(line('10.N1', '- **N1.**'));
      if (stage >= 2) for (const name of ['N3', 'N4']) add(line('10.' + name, '- **' + name + '.**'));
    }
    pieces.push('## 11. Milestones and acceptance criteria');
    for (let current = 1; current <= stage; current++) {
      const title = [...byTitle.keys()].find(value => value.startsWith(`M${current} — `));
      addSection(title);
    }
    if (stage === 6) addSection('12. Out of scope');
    const text = pieces.join('\n\n') + '\n';
    const criteria = [...text.matchAll(/^- \*\*(AC-\d+\.\d+)\*\*/gm)].map(match => match[1]);
    assert.equal(criteria.length, TOTALS[stage - 1]);
    const manifest = {
      schema_version: 1, stage: `M${stage}`, milestones: scope,
      previous_stage: stage === 1 ? null : `../M${stage - 1}/stage.json`,
      progression: 'Run this stage only after explicit operator selection. Advance only after independent acceptance of the previous stage; seed the next run from an immutable copy of its accepted product.',
      spec: 'spec/SPEC.md', spec_extra: ['spec/maze.txt'],
      canonical_spec: '../../spec/SPEC.md', canonical_spec_sha256: digest(source),
      spec_sha256: digest(text), maze_sha256: digest(maze),
      criteria, expected_tests: criteria.length,
      verifier_scope_arguments: ['--milestones', scope.join(',')],
      upstream: { repository: provenance.repository, commit: provenance.commit,
        path: provenance.path, license: provenance.license },
      source_fragments: used.map(id => sourceFragments.get(id)),
      notes: ['No game implementation or seed code is supplied.',
        'Normative source fragments and acceptance criteria are copied verbatim. Stage-boundary prose schedules effects without changing numeric values or verifier criteria.',
        'Browser/pixel evidence is automated; human visual/playability review remains separate.'],
    };
    output.set(`M${stage}/spec/SPEC.md`, text);
    output.set(`M${stage}/spec/maze.txt`, maze);
    output.set(`M${stage}/stage.json`, JSON.stringify(manifest, null, 2) + '\n');
  }
  return output;
}

export function fromCanonical() {
  return deriveStages(readFileSync(path.join(fixtureRoot, 'spec/SPEC.md'), 'utf8'),
    readFileSync(path.join(fixtureRoot, 'spec/maze.txt'), 'utf8'),
    JSON.parse(readFileSync(path.join(fixtureRoot, 'PROVENANCE.json'), 'utf8')));
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  assert(process.argv.slice(2).every(arg => arg === '--check'), 'Only --check is supported');
  for (const [name, text] of fromCanonical()) {
    const destination = path.join(here, name);
    if (process.argv.includes('--check')) assert.equal(readFileSync(destination, 'utf8'), text, `${name} is stale`);
    else { mkdirSync(path.dirname(destination), { recursive: true }); writeFileSync(destination, text); }
  }
  console.log(process.argv.includes('--check') ? 'All six stage fixtures match canonical source.' : 'Generated six stage fixtures; no game code written.');
}
