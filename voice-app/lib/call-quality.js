'use strict';

const {performance} = require('node:perf_hooks');

// These are application arrival gaps, independent of the PBX's RTP counters.
// Keep only aggregates. Bound the outstanding transcription timing map.
function callQuality(clock = () => performance.now()) {
  const started = clock();
  let lastFrame, lastTranscript;
  const stopped = new Map();
  const totals = {frames:0, arrivalGapsOver250ms:0, maxArrivalGapMs:null,
    finalTranscripts:0, shortTranscripts:0, emptyTranscripts:0, suppressed:0,
    held:0, repeatRequests:0, timedTranscripts:0, maxTranscriptionMs:null};
  const elapsed = (now, before) => Math.max(0, Math.round(now - before));
  return {
    frame() {
      const now = clock();
      if (lastFrame !== undefined) {
        const gap = elapsed(now, lastFrame);
        totals.maxArrivalGapMs = Math.max(totals.maxArrivalGapMs || 0, gap);
        if (gap > 250) totals.arrivalGapsOver250ms++;
      }
      totals.frames++;
      lastFrame = now;
    },
    stopped(id) {
      if (typeof id !== 'string' || !id || id.length > 128) return;
      stopped.set(id, clock());
      if (stopped.size > 16) stopped.delete(stopped.keys().next().value);
    },
    final(id, words, suppressed) {
      const now = clock();
      if (stopped.has(id)) {
        totals.maxTranscriptionMs = Math.max(totals.maxTranscriptionMs || 0, elapsed(now, stopped.get(id)));
        totals.timedTranscripts++;
        stopped.delete(id);
      }
      if (!words) { totals.emptyTranscripts++; return; }
      totals.finalTranscripts++;
      if (words <= 3) totals.shortTranscripts++;
      if (suppressed) totals.suppressed++;
      lastTranscript = now;
    },
    hold() { totals.held++; },
    repeat() { totals.repeatRequests++; },
    summary() {
      const now = clock();
      return {...totals, durationMs:elapsed(now, started),
        lastFrameAgeMs:lastFrame === undefined ? null : elapsed(now, lastFrame),
        lastTranscriptAgeMs:lastTranscript === undefined ? null : elapsed(now, lastTranscript)};
    },
  };
}

// A short answer, a label or a dictated word may be intentional. Hold only
// incomplete phrasing and runs of fragments. Never manufacture message text.
function callerPacing(clock = () => performance.now()) {
  let lastFragment = -Infinity, lastPrompt = -Infinity;
  return {
    observe(text, {answer, labels = []} = {}) {
      const now = clock();
      const words = text.toLowerCase().replace(/[’]/g, "'").replace(/[.,?!…]+/g,' ').trim().replace(/\s+/g,' ');
      const brief = words.split(' ').length <= 3;
      const compact = s => s.toLowerCase().replace(/[\s._-]/g, '');
      const clear = answer || labels.some(label => compact(label) === compact(words)) ||
        /^(?:yes|no|stop|wait|hold on|repeat(?: that)?|next(?: windows| groups| sessions)?|more|continue|cancel|goodbye|send it(?: then)?|go ahead|read more|read it|start over|status|working|waiting|unread|list (?:sessions|groups|windows)|are you there|can you hear me)$/.test(words);
      if (clear) { lastFragment = -Infinity; return 'ready'; }
      const unfinished = /(?:^| )(?:and|or|because|but|the|to|tell|called|that i|i heard|i'm asking|i am asking)$/.test(words);
      const mixed = /[a-z]/i.test(text) && /\p{L}/u.test(text.replace(/[a-z]/ig,''));
      const broken = brief && (mixed || /^(?:me|seen|firstly|oh the|i mean|what i|well i|i was|can you|could you)$/.test(words));
      const tail = now - lastFragment <= 6500 && /^(?:[a-z]+|(?:oh|i|was|yeah|well) .{1,15})$/.test(words);
      if (unfinished || broken || tail) { lastFragment = now; return 'hold'; }
      lastFragment = -Infinity;
      return brief ? 'short' : 'ready';
    },
    mayAsk() {
      const now = clock();
      if (now - lastPrompt < 15000) return false;
      lastPrompt = now;
      return true;
    },
  };
}

module.exports = {callQuality, callerPacing};
