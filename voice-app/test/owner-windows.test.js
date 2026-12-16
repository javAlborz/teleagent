'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {windowQuery,windowSpeech,pickerTurn} = require('../lib/owner-windows');
const {isToolAvailable} = require('../lib/controller-capabilities');
const now = 1700000000000;
const observedAt = new Date(now).toISOString();
test('attention puts input requests first across pages without counting overlaps twice', () => {
  const windows = Array.from({length:7},(_,i) => ({name:'Item'+i, groups:['Home'], split:false,
    panes:[{agent:'codex', flags:{waiting:i===6,working:false,unread:true}}]}));
  const result = windowQuery({observedAt,windows},{window_filter:'attention'},now);
  const first = windowSpeech(result);
  assert.match(first.text,/Waiting for input.*Item6.*Unread output.*Item0/);
  assert.equal(first.text.match(/Item6/g).length,1);
  assert.match(windowSpeech(result,first.cursor,'next').text,/Unread output.*Item4.*Item5/);
  assert.equal(windows[0].name,'Item0');
  assert.match(pickerTurn('Are there only two states?',null,true).response_text,/three markers.*Clear means no markers/i);
  assert.equal(pickerTurn('Tell A what the window markers mean.',null,true),null);
});
const pane = {agent:'codex', flags:{waiting:false,working:true,unread:true}, sessionId:'hidden'};
const one = {name:'Lab A',groups:['Infra','Code'],split:false,panes:[pane], history:'private'};
const two = {name:'Lab B',groups:['Infra'],split:true,panes:[
  {agent:'pi',flags:null},{agent:'claude',flags:{waiting:true,working:false,unread:true}},
]};
const raw = {observedAt, windows:[one,two]};
test('combined markers include working-only windows and count split windows just once', () => {
  const solo = flags => ({...one, name:'Solo', panes:[{...pane, flags:{...pane.flags, unread:false, ...flags}}]});
  const observed = {observedAt, windows:[solo(),two,solo({working:false})]};
  const result = windowQuery(observed,{window_filter:'marked'},now);
  assert.deepEqual(result.windows.map(w => w.name),['Solo','Lab B']);
  assert.match(windowSpeech(result).text,/Solo.*working.*Lab B.*waiting and unread/);
  assert.equal(windowQuery(observed,{window_filter:'attention'},now).windows.length,1);
  const onlyWork = {observedAt,windows:[solo()]};
  assert.match(windowSpeech(windowQuery(onlyWork,{window_filter:'attention'},now)).text,/waiting or unread/);
});
test('display corrections are narrow and never create a native action', () => {
  const a = {action:'list_agent_windows', window_filter:'attention'};
  for (const text of ['Do we have a session called A or B?',
    'Read the latest unread reply from Blue.', 'Okay. Tell Blue to proceed.', 'List waiting in Work.',
    'Is there a session named Blue?\nSend a message.', 'Is there a session called Blue in Code?']) {
    assert.equal(pickerTurn(text,a,true), a);
  }
  assert.equal(pickerTurn('Yes.',a,false),a);
  assert.match(pickerTurn('Call me when it’s done.',a,true).response_text,/cannot place a callback/);
  assert.match(pickerTurn('Read the latest unread reply.',a,true).response_text,/Which enrolled session/);
});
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

test('only explicit window questions and adjacent follow-ups carry display filters', () => {
  const wrong = {action:'request_owner_instruction',session_label:'Blue',message:'no'};
  const prior = {tmux_group:'Lab',window_filter:'working',session_label:'discard'};
  for (const [words,filter] of [['What needs my attention?', 'attention'],['List waiting or unread windows','attention'],
    ['Which agents are waiting for my input?', 'waiting'], ['Show me working windows','working'],
    ['Which windows have unread replies?', 'unread']]) {
    assert.deepEqual(pickerTurn(words,wrong,false), {action:'list_agent_windows',window_filter:filter});
  }
  for (const text of ['just waiting', 'and the waiting ones?', 'What about waiting windows?']) {
    assert.deepEqual(pickerTurn(text,wrong,true,prior),{action:'list_agent_windows',window_filter:'waiting',tmux_group:'Lab'});
    assert.equal(pickerTurn(text,wrong,false,prior),wrong);
  }
  for (const text of ['Next windows and send it', 'Read my unread replies', 'Just waiting\nmore', 'More about Blue',
    'Say that again to Blue', 'Start over and send it', 'List waiting in Work']) {
    assert.equal(pickerTurn(text,wrong,true,prior),wrong);
  }
});
