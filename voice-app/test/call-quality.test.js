'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {callQuality, callerPacing} = require('../lib/call-quality');

test('only observed audio and matched end-of-speech times contribute to gap and latency counters', () => {
  let now = 0;
  const stats = callQuality(() => now);
  assert.equal(stats.summary().maxArrivalGapMs,null);
  stats.frame(); stats.stopped('private-id');
  now = 20; stats.frame(); stats.final('other',2,false);
  assert.equal(stats.summary().maxTranscriptionMs,null);
  now = 320; stats.frame(); stats.final('private-id',1,true);
  now = 400; stats.final('unknown',0,false);
  assert.deepEqual(stats.summary(), {frames:3,arrivalGapsOver250ms:1,maxArrivalGapMs:300,finalTranscripts:2,
    shortTranscripts:2,emptyTranscripts:1,suppressed:1,held:0,repeatRequests:0,timedTranscripts:1,
    maxTranscriptionMs:320,durationMs:400,lastFrameAgeMs:80,lastTranscriptAgeMs:80});
});

test('one-word dictation, explicit labels and control turns survive poor input', () => {
  let now = 0;
  const pacing = callerPacing(() => now);
  for (const text of ['Yes.', 'Stop.', 'Read more', 'Send it then.', 'List groups','Waiting','Next windows']) {
    assert.equal(pacing.observe('I heard'), 'hold');
    assert.equal(pacing.observe(text), 'ready');
  }
  assert.equal(pacing.observe('or',{answer:true}),'ready');
  assert.equal(pacing.observe('Me',{labels:['Me']}),'ready');
  assert.equal(pacing.observe('I heard'),'hold');
  assert.equal(pacing.observe('Tell Atlas done'),'short');
  assert.equal(pacing.observe('Could you'),'hold');
  assert.equal(pacing.observe('Continue the investigation.'),'short');
  assert.equal(pacing.mayAsk(),true);
  now += 14999; assert.equal(pacing.mayAsk(),false);
  now += 1; assert.equal(pacing.mayAsk(),true);
});
