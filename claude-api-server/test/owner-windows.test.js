'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {parseWindows} = require('../owner-tmux-groups');
const {createOwnerPhoneApi} = require('../owner-phone-api');

const opts = {home:'/home/test', excludedRoots:['/home/test/dev/secret'], now:1700000000000, realpath:x => x};
const row = 'main|@1|Lab|1|%1|123|0|codex|/home/test/dev/x|1:123:1700000000:011';
const parse = (...rows) => parseWindows(rows.join('\n'), opts).windows;
test('linked split windows show effective independent bits once per pane and omit internals', () => {
  const part = row.replace('|1|%', '|2|%');
  const pi = part.replace('%1|123', '%2|124').replace('codex','pi').replace('123:1700000000:011','124:1700000000:100');
  const [window] = parse(part,pi,part.replace('main','alt'),pi.replace('main','alt'));
  assert.deepEqual(window,{name:'Lab',groups:['alt','main'],split:true,panes:[
    {agent:'codex',flags:{waiting:false,working:true,unread:true}},
    {agent:'pi',flags:{waiting:true,working:false,unread:false}},
  ]});
  assert.equal(parse(row.replace('Lab','private/unsafe'))[0].name,null);
  assert.deepEqual(parse(row.replace('codex','bash')),[]);
  assert.deepEqual(parse(row.replace('|0|codex','|1|codex')),[]);
});
test('unknown, old, future and mismatched observations never imply a clear pane', () => {
  for (const mark of ['', '1:234:1700000000:011','1:123:1699999979:011','1:123:1700000001:011','2:123:1700000000:011']) {
    assert.equal(parse(row.replace(/1:123:.+$/,mark))[0].panes[0].flags, null);
  }
  assert.equal(parse(row.replace(':011',':000'))[0].panes[0].flags.unread,false);
});
test('deny linked protected windows, mixed splits, bad framing and excessive inventory', () => {
  const part = row.replace('|1|%','|2|%');
  assert.deepEqual(parse(row,row.replace('main','ufst')),[]);
  assert.deepEqual(parse(part),[]);
  for (const dir of ['ufst/x','phone','dev/secret','.config','ThinkPad','tmp']) {
    assert.deepEqual(parse(part,part.replace('%1','%2').replace('dev/x',dir)),[]);
  }
  assert.deepEqual(parseWindows(row,{...opts, realpath:() => '/home/test/ufst'}).windows,[]);
  for (const input of [row+'|hidden',row+'\n'+row.replace(':011',':100'),(row+'\n').repeat(129)]) {
    assert.throws(() => parse(input),{code:'OWNER_WINDOWS_UNAVAILABLE'});
  }
});
test('phone picker accepts no arguments and checks both locks again on return',async () => {
  const calls = [];
  const api = createOwnerPhoneApi({
    assertWindowRead:() => calls.push('host'),
    coordinator:{store:{assertUnlocked:() => calls.push('store')}},
    broker:{windows:async () => {calls.push('windows');return {windows:[]};}},
  });
  await assert.rejects(api.handle('windows',{sessionId:'untrusted'}));
  assert.deepEqual(calls,[]);
  assert.deepEqual(await api.handle('windows',{}),{windows:[]});
  assert.deepEqual(calls,['host','store','windows','host','store']);
});
