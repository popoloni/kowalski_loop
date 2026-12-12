// Observe the game's native Web Audio graph. The probe never generates audio;
// its unconnected analyser branches only read nodes already routed to speakers.
import { assert } from './lib.mjs';

export function installAudioProbe() {
  let gesture = false, commands = 0;
  const violations = [], contexts = [], taps = [];
  for (const event of ['keydown', 'pointerdown', 'pointerup', 'touchend', 'click']) {
    window.addEventListener(event, e => { if (e.isTrusted) gesture = true; }, { capture: true });
  }
  const checkGesture = operation => { if (!gesture) violations.push(operation + ' before a trusted user gesture'); };
  const constructors = new Map(), resumedPrototypes = new Set();
  for (const name of ['AudioContext', 'webkitAudioContext']) {
    const Native = window[name];
    if (!Native) continue;
    if (!constructors.has(Native)) {
      constructors.set(Native, new Proxy(Native, { construct(target, args, newTarget) {
        checkGesture('AudioContext creation');
        const context = Reflect.construct(target, args, newTarget);
        contexts.push(context);
        return context;
      } }));
    }
    window[name] = constructors.get(Native);
    if (!resumedPrototypes.has(Native.prototype)) {
      resumedPrototypes.add(Native.prototype);
      const resume = Native.prototype.resume;
      if (resume) Native.prototype.resume = function (...args) {
        checkGesture('AudioContext resume');
        return Reflect.apply(resume, this, args);
      };
    }
  }

  function readTap(tap) {
    tap.analyser.getFloatTimeDomainData(tap.data);
    for (const value of tap.data) if (Number.isFinite(value)) tap.peak = Math.max(tap.peak, Math.abs(value));
  }
  if (window.AudioNode) {
    const connect = AudioNode.prototype.connect, disconnect = AudioNode.prototype.disconnect;
    AudioNode.prototype.connect = function (destination, ...args) {
      const result = Reflect.apply(connect, this, [destination, ...args]);
      commands++;
      if (destination === this.context.destination) {
        const output = args[0] ?? 0;
        let tap = taps.find(t => t.source === this && t.output === output && t.active);
        if (!tap) {
          const analyser = this.context.createAnalyser();
          analyser.fftSize = 8192;
          analyser.smoothingTimeConstant = 0;
          Reflect.apply(connect, this, [analyser, output]);
          tap = { source: this, output, analyser, data: new Float32Array(analyser.fftSize), peak: 0, active: true };
          taps.push(tap);
        }
      }
      return result;
    };
    AudioNode.prototype.disconnect = function (...args) {
      const affected = taps.filter(t => t.source === this && t.active &&
        (!args.length || typeof args[0] === 'number' && args[0] === t.output ||
          args[0] === this.context.destination && (args.length < 2 || args[1] === t.output)));
      // Short effects can finish before the next browser poll. Retain their
      // measured samples before the game's own disconnect removes the route.
      for (const tap of affected) readTap(tap);
      const result = Reflect.apply(disconnect, this, args);
      commands++;
      for (const tap of affected) {
        tap.active = false;
        try { Reflect.apply(disconnect, this, [tap.analyser, tap.output]); } catch {}
      }
      return result;
    };
  }
  // An existing continuously running oscillator is valid: an effect can use
  // its gain/frequency envelope instead of starting another source. Require an
  // actual native graph/source/parameter operation after each event checkpoint,
  // so an unchanged background tone cannot satisfy a labels-only effect.
  for (const name of ['AudioScheduledSourceNode', 'AudioBufferSourceNode', 'OscillatorNode', 'ConstantSourceNode']) {
    const proto = window[name]?.prototype;
    if (!proto) continue;
    for (const method of ['start', 'stop']) {
      if (!Object.hasOwn(proto, method)) continue;
      const original = proto[method];
      proto[method] = function (...args) {
        const result = Reflect.apply(original, this, args);
        commands++;
        return result;
      };
    }
  }
  if (window.AudioParam) {
    const proto = AudioParam.prototype;
    for (const method of ['setValueAtTime', 'linearRampToValueAtTime', 'exponentialRampToValueAtTime',
      'setTargetAtTime', 'setValueCurveAtTime', 'cancelScheduledValues', 'cancelAndHoldAtTime']) {
      const original = proto[method];
      if (!original) continue;
      proto[method] = function (...args) {
        const result = Reflect.apply(original, this, args);
        commands++;
        return result;
      };
    }
    const value = Object.getOwnPropertyDescriptor(proto, 'value');
    if (value?.set) Object.defineProperty(proto, 'value', { ...value, set(next) {
      Reflect.apply(value.set, this, [next]);
      commands++;
    } });
  }
  window.__sparkAudioProbe = {
    begin() {
      for (const tap of taps) tap.peak = 0;
      return { commands };
    },
    read() {
      for (const tap of taps) if (tap.active) readTap(tap);
      return { gesture, commands, contexts: contexts.length, violations: [...violations],
        peak: Math.max(0, ...taps.map(tap => tap.peak)) };
    },
  };
}

export const beginAudioObservation = g => g.page.evaluate(() => window.__sparkAudioProbe.begin());

export async function assertSynthesizedAudio(g, before, label, timeout = 1000) {
  const deadline = Date.now() + timeout;
  let evidence;
  do {
    evidence = await g.page.evaluate(() => window.__sparkAudioProbe.read());
    assert(!evidence.violations.length, evidence.violations.join('; '));
    if (evidence.gesture && evidence.contexts > 0 && evidence.commands > before.commands && evidence.peak > 0.00001) return evidence;
    await g.page.waitForTimeout(20);
  } while (Date.now() < deadline);
  assert(false, `${label} must produce native Web Audio output and an audio operation after the event, not only lastSfx; observed ${JSON.stringify(evidence)}`);
}
