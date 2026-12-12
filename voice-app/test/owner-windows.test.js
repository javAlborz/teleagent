'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {windowQuery,windowSpeech} = require('../lib/owner-windows');
const {isToolAvailable} = require('../lib/controller-capabilities');
const now = 1700000000000;
const observedAt = new Date(now).toISOString();
const pane = {agent:'codex', flags:{waiting:false,working:true,unread:true}, sessionId:'hidden'};
const one = {name:'Lab A',groups:['Infra','Code'],split:false,panes:[pane], history:'private'};
const two = {name:'Lab B',groups:['Infra'],split:true,panes:[
  {agent:'pi',flags:null},{agent:'claude',flags:{waiting:true,working:false,unread:true}},
]};
const raw = {observedAt, windows:[one,two]};
test('marker totals count windows, allow overlap, include unknowns and strip untrusted fields',() => {
  const overview = windowQuery(raw,{},now);
  assert.deepEqual(overview.counts,{waiting:1,working:1,unread:2});
  assert.equal(overview.unknown,1);
  assert.deepEqual(overview.windows,[]);
  assert.match(windowSpeech(overview).text,/Status is incomplete for 1 of 2/);
  for (const [filter,count] of [['working',1],['waiting',1],['attention',2],['unread',2],['all',2]]) {
    const result = windowQuery(raw,{window_filter:filter,tmux_group:'infra'},now);
    assert.equal(result.windows.length,count);
    assert.doesNotMatch(JSON.stringify(result),/hidden|private|sessionId|history/);
  }
  assert.equal(windowQuery(raw,{window_name:'laba'},now).total,1);
  assert.equal(windowQuery(raw,{tmux_group:'code'},now).total,1);
  assert.equal(windowQuery(raw,{tmux_group:'co'},now).total,0);
});
test('reject invalid, stale, future and ambiguous picker results',() => {
  const bad = {code:'OWNER_WINDOWS_UNAVAILABLE'};
  for (const args of [{session_label:'Lab A'},{window_filter:'idle'},{window_name:'../x'}]) {
    assert.throws(() => windowQuery(raw,args,now),bad);
  }
  for (const stamp of [now-1,now+20001]) assert.throws(() => windowQuery(raw,{},stamp),bad);
  for (const windows of [[one,one],[{...one,panes:[{...pane,flags:{}}]}],[{...one,name:'bad/value'}]]) {
    assert.throws(() => windowQuery({observedAt,windows},{window_name:'Lab A'},now),bad);
  }
});
test('every page is fresh and a changed result resets the cursor',() => {
  const windows = Array.from({length:7},(_,i) => ({...one,name:'window'+i}));
  const query = () => windowQuery({observedAt,windows},{window_filter:'all'},now);
  const first = windowSpeech(query());
  assert.equal(first.cursor.offset,5);
  assert.match(first.text,/remaining 2/);
  const next = windowSpeech(query(),first.cursor,true);
  assert.match(next.text,/window5/);
  assert.doesNotMatch(next.text,/window0/);
  windows[0].name = 'updated';
  assert.match(windowSpeech(query(),first.cursor,true).text,/updated/);
});
test('CPU pressure permits only picker in the native owner conversation',() => {
  const c = {conversationMode:'owner_sessions',ownerSessionsAvailable:false,controllerAvailable:true,
    reasonCode:'OWNER_HOST_RESOURCE_PRESSURE'};
  assert.equal(isToolAvailable('list_agent_windows',c),true);
  assert.equal(isToolAvailable('request_owner_instruction',c),false);
  for (const override of [{controllerAvailable:false},{reasonCode:'VOICE_EXECUTION_LOCKED'},{conversationMode:'legacy'}]) {
    assert.equal(isToolAvailable('list_agent_windows',{...c,...override}),false);
  }
});
