'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');
const http = require('node:http');
const crypto = require('node:crypto');
const { WebSocketServer } = require('ws');
const { OwnerCodexClient } = require('../owner-codex-client');
const { OwnerClaudeClient, readClaudeRegistration } = require('../owner-claude-client');
const { endpointIdentity, socketIdentity } = require('../owner-session-endpoint');
const {
  OwnerSessionDeliveryStore, inspectOwnerSession, deliverOwnerSession, requestPlan, hash,
} = require('../owner-session-delivery');
const { canonicalJson, TOKEN_PURPOSE, PBX_EVIDENCE_METHOD } = require('../../lib/telecap2-execution-capability');

const SESSION = '01000000-0000-7000-8000-000000000001';
const NOW = 1800000000000;
const keys = crypto.generateKeyPairSync('ed25519');

function directory(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'ta-owner-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  return root;
}

async function listen(server, socket) {
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(socket, resolve); });
  fs.chmodSync(socket, 0o600);
}

async function codexFixture(t) {
  const root = directory(t);
  const server = http.createServer();
  const sockets = new WebSocketServer({ server });
  const socketPath = path.join(root, 'rpc.sock');
  await listen(server, socketPath);
  const state = { calls: [], status: 'idle', loaded: true, dropDelivery: false, turnId: 'turn_current' };
  sockets.on('connection', (socket) => socket.on('message', (data) => {
    const call = JSON.parse(data);
    state.calls.push(call);
    if (!Object.hasOwn(call, 'id')) return;
    let result;
    if (call.method === 'initialize') result = { userAgent: 'fixture' };
    else if (call.method === 'thread/loaded/list') result = { data: state.loaded ? [SESSION] : [] };
    else if (call.method === 'thread/read') result = { thread: { id: SESSION, cwd: root,
      status: { type: state.status }, canAcceptDirectInput: true, preview: 'SECRET-NOT-RETURNED' } };
    else if (call.method === 'thread/turns/list') result = { data: state.historyTurns || [{ id: state.turnId,
      status: state.status === 'active' ? 'inProgress' : 'completed', items: [
        { type: 'userMessage', content: [{ type: 'text', text: 'hello' }] },
        ...(call.params.itemsView === 'full' ? [{ type: 'commandExecution',
          aggregatedOutput: state.largeToolOutput ? 'x'.repeat(2 * 1024 * 1024) : 'SECRET-TOOL-OUTPUT' }] : []),
        { type: 'agentMessage', text: 'token=fixture-sensitive answer' },
      ] }] };
    else if (['turn/start', 'turn/steer'].includes(call.method)) {
      if (state.dropDelivery) { socket.terminate(); return; }
      result = call.method === 'turn/start' ? { turn: { id: state.turnId } } : { turnId: state.turnId };
    } else { socket.send(JSON.stringify({ id: call.id, error: { code: -32601 } })); return; }
    socket.send(JSON.stringify({ id: call.id, result }));
  }));
  const endpoint = { socketPath, pid: process.pid, uid: process.getuid() };
  const client = await new OwnerCodexClient({ endpoint, timeoutMs: 500 }).connect();
  t.after(async () => {
    client.close();
    for (const socket of sockets.clients) socket.terminate();
    await new Promise((resolve) => sockets.close(resolve));
    await new Promise((resolve) => server.close(resolve));
  });
  return { root, state, client, endpoint };
}

async function claudeFixture(t) {
  const root = directory(t);
  const registryRoot = path.join(root, 'sessions');
  const socketRoot = path.join(root, 'socks');
  fs.mkdirSync(registryRoot, { mode: 0o700 }); fs.mkdirSync(socketRoot, { mode: 0o700 });
  const received = [];
  const sockets = new Set();
  const server = net.createServer((socket) => {
    sockets.add(socket);
    socket.on('close', () => sockets.delete(socket));
    socket.on('data', (bytes) => received.push(bytes.toString()));
  });
  const socketPath = path.join(socketRoot, `${process.pid}.sock`);
  await listen(server, socketPath);
  const identity = endpointIdentity({ socketPath, pid: process.pid, uid: process.getuid() });
  const record = { pid: process.pid, sessionId: SESSION, procStart: identity.process.start,
    messagingSocketPath: socketPath, peerProtocol: 1, kind: 'interactive', cwd: root, status: 'idle' };
  const filename = path.join(registryRoot, `${process.pid}.json`);
  fs.writeFileSync(filename, JSON.stringify(record), { mode: 0o600 });
  const registration = { registryRoot, socketRoot, pid: process.pid, uid: process.getuid() };
  const client = await new OwnerClaudeClient({ registration, timeoutMs: 500 }).connect();
  t.after(async () => {
    client.close(); for (const socket of sockets) socket.destroy();
    await new Promise((resolve) => server.close(resolve));
  });
  return { root, client, registration, record, filename, received };
}

function authority(plan, overrides = {}) {
  const bindings = { controllerKeyId: 'test-execution', approvalId: 'test-approval',
    evidenceSha256: 'a'.repeat(64), controllerArmKeyId: 'test-arm',
    controllerArmKeyFingerprint: 'b'.repeat(64), pbxAttesterKeyId: 'test-pbx',
    pbxAttesterKeyFingerprint: 'c'.repeat(64) };
  // Synthetic signed execution receipt, not simulated handset acceptance.
  const claims = { v: 2, purpose: TOKEN_PURPOSE, controller_key_id: bindings.controllerKeyId,
    approval_id: bindings.approvalId, evidence_sha256: bindings.evidenceSha256,
    controller_arm_key_id: bindings.controllerArmKeyId,
    controller_arm_key_fingerprint: bindings.controllerArmKeyFingerprint,
    pbx_attester_key_id: bindings.pbxAttesterKeyId, pbx_attester_key_fingerprint: bindings.pbxAttesterKeyFingerprint,
    evidence_method: PBX_EVIDENCE_METHOD, job_id: plan.operationId, operation: 'owner-session-message',
    request_sha256: hash(plan.message), plan_sha256: hash(plan),
    target: `owner-${plan.provider}:${plan.sessionId}`, provider: plan.provider,
    profile: `owner-${plan.provider}-session`, iat: NOW / 1000, exp: NOW / 1000 + 30,
    nonce: crypto.randomBytes(32).toString('base64url'), ...overrides };
  const encode = (value) => Buffer.from(canonicalJson(value)).toString('base64url');
  const signed = `${encode({ alg: 'EdDSA', kid: bindings.controllerKeyId, typ: 'TELEAGENT_EXECUTION_CAPABILITY' })}.${encode(claims)}`;
  return { authority: { bindings, publicKeys: { [bindings.controllerKeyId]: keys.publicKey } },
    capability: `telecap2.${signed}.${crypto.sign(null, Buffer.from(signed), keys.privateKey).toString('base64url')}` };
}

async function deliveryFixture(t, options = {}) {
  const fixture = await codexFixture(t);
  const request = { operationId: 'job_fixture', provider: 'codex', sessionId: SESSION,
    sessionFingerprint: (await inspectOwnerSession(fixture.client, 'codex', SESSION)).sessionFingerprint,
    message: 'Please review the test fixture', ...options };
  const store = new OwnerSessionDeliveryStore({ dbPath: path.join(fixture.root, 'delivery.sqlite'), now: () => NOW });
  t.after(() => { if (store.db.open) store.close(); });
  return { ...fixture, request, store, ...authority(requestPlan(request)) };
}

test('native Codex inventory/history redact output and never subscribe, resume, or launch', async (t) => {
  const { client, state } = await codexFixture(t);
  assert.deepEqual(await client.loaded(), [SESSION]);
  const metadata = await client.read(SESSION);
  assert.equal(metadata.status, 'idle'); assert.equal('preview' in metadata, false);
  const history = await client.history(SESSION);
  assert.equal(history.messages.length, 2);
  assert.match(history.messages[1].text, /REDACTED/);
  assert.equal(history.latestTurn.status, 'completed');
  assert.match(history.latestTurn.reply.text, /REDACTED/);
  assert.doesNotMatch(JSON.stringify(history), /fixture-sensitive|SECRET/);
  assert.ok(state.calls.every((call) => ['initialize', 'initialized', 'thread/loaded/list',
    'thread/read', 'thread/turns/list'].includes(call.method)));
});

test('latest native reply belongs only to the newest turn, including unfinished and empty turns', async (t) => {
  const { client, state } = await codexFixture(t);
  const older = { status: 'completed', items: [{ type: 'agentMessage', text: 'Old test complete.' }] };
  for (const status of ['inProgress', 'failed', 'interrupted', 'completed']) {
    state.historyTurns = [{ status, items: [{ type: 'userMessage', content: [{ type: 'text', text: 'New task' }] }] }, older];
    const history = await client.history(SESSION);
    assert.equal(history.latestTurn.status, status);
    assert.equal(history.latestTurn.reply, null);
    assert.ok(history.messages.some((message) => message.text === 'Old test complete.'));
  }
  state.historyTurns = [{ status: 'completed', items: [
    { type: 'agentMessage', text: 'Working.' },
    { type: 'agentMessage', text: 'token=fixture-sensitive New result.' },
  ] }, older];
  const history = await client.history(SESSION);
  assert.match(history.latestTurn.reply.text, /New result/);
  assert.doesNotMatch(JSON.stringify(history.latestTurn), /fixture-sensitive|Old test complete/);
  state.historyTurns = [];
  assert.deepEqual((await client.history(SESSION)).latestTurn, { status: 'unknown', reply: null });
});

test('native summary history succeeds when full tool output exceeds the unchanged transport bound', async (t) => {
  const { client, state } = await codexFixture(t);
  state.largeToolOutput = true;
  const history = await client.history(SESSION);
  assert.equal(history.messages.length, 2);
  assert.equal(client.maxPayload, 1024 * 1024);
  await assert.rejects(client._request('thread/turns/list', {
    threadId: SESSION, limit: 3, sortDirection: 'desc', itemsView: 'full',
  }), { code: 'OWNER_SESSION_TRANSPORT_LOST' });
});

test('one exact capability admits one native delivery and replay returns its receipt', async (t) => {
  const fixture = await deliveryFixture(t);
  const result = await deliverOwnerSession(fixture);
  assert.equal(result.state, 'accepted'); assert.equal(result.completed, false);
  assert.deepEqual(await deliverOwnerSession(fixture), result);
  const calls = fixture.state.calls.filter((call) => call.method === 'turn/start');
  assert.equal(calls.length, 1);
  assert.deepEqual(Object.keys(calls[0].params).sort(), ['clientUserMessageId', 'input', 'threadId']);
  assert.equal(calls[0].params.input[0].text, fixture.request.message);
  assert.equal(calls[0].params.clientUserMessageId, result.receipt.messageId);
  const rows = fixture.store.db.prepare('SELECT * FROM owner_session_deliveries').all();
  assert.doesNotMatch(JSON.stringify(rows), /Please review|telecap2\./);
  await assert.rejects(deliverOwnerSession({ ...fixture, request: { ...fixture.request, message: 'changed' } }),
    { code: 'OWNER_SESSION_IDEMPOTENCY_CONFLICT' });
});

test('missing, forged, expired, and differently bound approval all fail before native delivery', async (t) => {
  const fixture = await deliveryFixture(t);
  for (const capability of ['', `${fixture.capability}x`,
    authority(requestPlan(fixture.request), { exp: NOW / 1000 }).capability,
    authority(requestPlan(fixture.request), { plan_sha256: 'd'.repeat(64) }).capability]) {
    await assert.rejects(deliverOwnerSession({ ...fixture, capability }));
  }
  assert.equal(fixture.state.calls.some((call) => call.method === 'turn/start'), false);
  assert.equal(fixture.store.db.prepare('SELECT count(*) n FROM owner_session_replay').get().n, 0);
});

test('ambiguous socket loss is durable and cannot resend after database reopen', async (t) => {
  const fixture = await deliveryFixture(t);
  fixture.state.dropDelivery = true;
  const first = await deliverOwnerSession(fixture);
  assert.equal(first.state, 'outcome_unknown');
  fixture.store.close();
  const reopened = new OwnerSessionDeliveryStore({ dbPath: path.join(fixture.root, 'delivery.sqlite'), now: () => NOW });
  t.after(() => reopened.close());
  const again = await deliverOwnerSession({ ...fixture, store: reopened });
  assert.equal(again.state, 'outcome_unknown');
  assert.equal(fixture.state.calls.filter((call) => call.method === 'turn/start').length, 1);
});

test('panic locks new admissions without claiming the owner agent has stopped', async (t) => {
  const fixture = await deliveryFixture(t);
  assert.deepEqual(fixture.store.lock(), { locked: true, quiesced: false });
  await assert.rejects(deliverOwnerSession(fixture), { code: 'OWNER_SESSION_PANIC_LOCKED' });
  assert.equal(fixture.state.calls.some((call) => call.method === 'turn/start'), false);
});

test('changed or unloaded sessions cannot consume authority', async (t) => {
  const fixture = await deliveryFixture(t);
  await assert.rejects(deliverOwnerSession({ ...fixture,
    request: { ...fixture.request, sessionFingerprint: 'f'.repeat(64) } }), { code: 'OWNER_SESSION_IDENTITY_CHANGED' });
  fixture.state.loaded = false;
  await assert.rejects(deliverOwnerSession(fixture), { code: 'OWNER_SESSION_NOT_LOADED' });
  assert.equal(fixture.store.db.prepare('SELECT count(*) n FROM owner_session_replay').get().n, 0);
});

test('steering binds the active turn and carries no configuration or permission overrides', async (t) => {
  const fixture = await deliveryFixture(t);
  fixture.state.status = 'active';
  await assert.rejects(deliverOwnerSession(fixture), { code: 'OWNER_SESSION_TURN_CHANGED' });
  fixture.request.expectedTurnId = 'turn_current';
  Object.assign(fixture, authority(requestPlan(fixture.request)));
  assert.equal((await deliverOwnerSession(fixture)).state, 'accepted');
  const call = fixture.state.calls.find((item) => item.method === 'turn/steer');
  assert.deepEqual(Object.keys(call.params).sort(), ['clientUserMessageId', 'expectedTurnId', 'input', 'threadId']);
  assert.equal(call.params.expectedTurnId, 'turn_current');
});

test('an outer transaction cannot roll back authority after an external effect', async (t) => {
  const fixture = await deliveryFixture(t);
  fixture.store.db.exec('BEGIN');
  await assert.rejects(deliverOwnerSession(fixture), { code: 'OWNER_SESSION_STORAGE_TRANSACTION_ACTIVE' });
  fixture.store.db.exec('ROLLBACK');
  assert.equal(fixture.state.calls.some((call) => call.method === 'turn/start'), false);
});

test('Claude uses exact native session ID without auth or bypass impersonation', async (t) => {
  const fixture = await claudeFixture(t);
  const result = await fixture.client.deliver({ threadId: SESSION, message: 'A fixture message' });
  assert.equal(result.state, 'submitted_unconfirmed'); assert.equal(result.completed, false);
  await new Promise((resolve) => setTimeout(resolve, 10));
  const frames = fixture.received.join('').trim().split('\n').map(JSON.parse);
  assert.equal(frames.length, 1); assert.equal(frames[0].session_id, SESSION);
  assert.equal(frames[0].priority, 'next'); assert.equal(frames[0].type, 'user');
  assert.equal('token' in frames[0], false); assert.equal('from' in frames[0], false);
  assert.equal(frames[0].message.content, 'A fixture message');
});

test('Claude /resume or recycled process registration refuses the old target', async (t) => {
  const fixture = await claudeFixture(t);
  fs.writeFileSync(fixture.filename, JSON.stringify({ ...fixture.record, sessionId: crypto.randomUUID() }));
  await assert.rejects(fixture.client.deliver({ threadId: SESSION, message: 'never sent' }),
    { code: 'OWNER_SESSION_IDENTITY_CHANGED' });
  fs.writeFileSync(fixture.filename, JSON.stringify({ ...fixture.record, procStart: '1' }));
  assert.throws(() => readClaudeRegistration(fixture.registration), { code: 'OWNER_SESSION_REGISTRATION_CHANGED' });
  assert.equal(fixture.received.length, 0);
});

test('Claude inherited-umask registration is allowed only within its private single-link boundary', async (t) => {
  const fixture = await claudeFixture(t);
  fs.chmodSync(fixture.filename, 0o664);
  assert.equal(readClaudeRegistration(fixture.registration).id, SESSION);
  fs.chmodSync(fixture.registration.registryRoot, 0o750);
  assert.throws(() => readClaudeRegistration(fixture.registration), { code: 'OWNER_SESSION_REGISTRATION_UNSAFE' });
  fs.chmodSync(fixture.registration.registryRoot, 0o700);
  fs.linkSync(fixture.filename, path.join(fixture.root, 'external-link'));
  assert.throws(() => readClaudeRegistration(fixture.registration), { code: 'OWNER_SESSION_REGISTRATION_UNSAFE' });
});

test('Claude history reads only bounded message records belonging to the selected session', async (t) => {
  const fixture = await claudeFixture(t);
  const logs = path.join(fixture.root, 'projects', fixture.root.replace(/[^a-zA-Z0-9]/g, '-'));
  fs.mkdirSync(logs, { recursive: true });
  fs.writeFileSync(path.join(logs, `${SESSION}.jsonl`), [
    { type: 'assistant', sessionId: crypto.randomUUID(), message: { content: 'WRONG_SESSION' } },
    { type: 'assistant', sessionId: SESSION, message: { content: [{ type: 'text', text: 'secret=hidden answer' },
      { type: 'tool_use', input: 'TOOL_SECRET' }] } },
  ].map(JSON.stringify).join('\n'), { mode: 0o600 });
  const history = fixture.client.history(SESSION);
  assert.equal(history.messages.length, 1);
  assert.match(history.messages[0].text, /REDACTED/);
  assert.doesNotMatch(JSON.stringify(history), /WRONG_SESSION|TOOL_SECRET|hidden/);
});

test('Claude newest reply never falls back to an earlier turn or claims uncertain completion', async (t) => {
  const f = await claudeFixture(t);
  const logs = path.join(f.root, 'projects', f.root.replace(/[^a-zA-Z0-9]/g, '-'));
  fs.mkdirSync(logs, { recursive: true });
  const file = path.join(logs, `${SESSION}.jsonl`);
  const record = (type, text, stop_reason = null) => ({ type, sessionId: SESSION,
    message: { content: text, stop_reason } });
  const rows = [record('user', 'Old request'), record('assistant', 'Old reply', 'end_turn'),
    record('user', 'New request')];
  const write = () => fs.writeFileSync(file, rows.map(JSON.stringify).join('\n'), { mode: 0o600 });
  write();
  assert.deepEqual(f.client.history(SESSION).latestTurn, { status: 'unknown', reply: null });
  rows.push({ type: 'user', sessionId: SESSION,
    message: { content: [{ type: 'tool_result', content: 'TOOL_SECRET' }] } });
  rows.push(record('assistant', 'secret=hidden New reply', 'end_turn')); write();
  const latest = f.client.history(SESSION).latestTurn;
  assert.equal(latest.status, 'completed');
  assert.match(latest.reply.text, /REDACTED.*New reply/);
  assert.doesNotMatch(JSON.stringify(latest), /hidden|Old reply|TOOL_SECRET/);
  fs.writeFileSync(f.filename, JSON.stringify({ ...f.record, status: 'busy' }));
  assert.equal(f.client.history(SESSION).latestTurn.status, 'inProgress');
  fs.writeFileSync(f.filename, JSON.stringify(f.record));
  rows.push(record('user', 'Another request'), record('assistant', 'Progress')); write();
  assert.equal(f.client.history(SESSION).latestTurn.status, 'unknown');
  fs.writeFileSync(file, '', { mode: 0o600 });
  assert.deepEqual(f.client.history(SESSION).latestTurn, { status: 'unknown', reply: null });
  assert.equal(f.received.length, 0);
});

test('socket replacement, symlinks, and foreign listener process are refused', async (t) => {
  const fixture = await codexFixture(t);
  const link = path.join(fixture.root, 'link.sock');
  fs.symlinkSync(fixture.endpoint.socketPath, link);
  assert.throws(() => socketIdentity(link, process.getuid()), { code: 'OWNER_SESSION_SOCKET_UNSAFE' });
  assert.throws(() => endpointIdentity({ ...fixture.endpoint, pid: process.ppid }));
  fs.chmodSync(fixture.endpoint.socketPath, 0o666);
  assert.throws(() => fixture.client.assertIdentity(), { code: 'OWNER_SESSION_SOCKET_UNSAFE' });
});

test('concurrent duplicate commits cannot dispatch twice', async (t) => {
  const fixture = await deliveryFixture(t);
  const results = await Promise.all([deliverOwnerSession(fixture), deliverOwnerSession(fixture)]);
  assert.ok(results.some((result) => result.state === 'accepted'));
  assert.equal(fixture.state.calls.filter((call) => call.method === 'turn/start').length, 1);
  assert.equal((await deliverOwnerSession(fixture)).state, 'accepted');
});

test('durable intent without a receipt remains unknown and does not resend', async (t) => {
  const fixture = await deliveryFixture(t);
  const plan = requestPlan(fixture.request);
  fixture.store.db.prepare('INSERT INTO owner_session_deliveries VALUES (?,?,?,NULL,?)')
    .run(plan.operationId, hash(plan), 'dispatching', NOW);
  const result = await deliverOwnerSession(fixture);
  assert.equal(result.state, 'outcome_unknown');
  assert.equal(fixture.state.calls.some((call) => call.method === 'turn/start'), false);
});

test('native transport refuses generic shell, resume, fork, and configuration RPCs', async (t) => {
  const { client, state } = await codexFixture(t);
  for (const method of ['process/spawn', 'thread/shellCommand', 'thread/resume', 'thread/fork', 'config/write']) {
    await assert.rejects(client._request(method, {}), { code: 'OWNER_SESSION_METHOD_DENIED' });
  }
  await client.loaded(); // A response is a barrier for preceding socket frames.
  assert.ok(state.calls.every((call) => ['initialize', 'initialized', 'thread/loaded/list'].includes(call.method)));
});

test('voice and controller cannot directly import native owner delivery', () => {
  const root = path.resolve(__dirname, '../..');
  for (const directoryName of ['voice-app', 'deploy']) {
    const walk = (directory) => {
      for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
        if (['node_modules', 'test', 'audio'].includes(entry.name)) continue;
        const filename = path.join(directory, entry.name);
        if (entry.isDirectory()) walk(filename);
        else if (entry.isFile() && /\.(?:js|service|socket|json)$/.test(entry.name)) {
          assert.doesNotMatch(fs.readFileSync(filename, 'utf8'), /owner-(?:codex-client|claude-client|session-delivery)/);
        }
      }
    };
    walk(path.join(root, directoryName));
  }
  for (const filename of ['server.js', 'worker-session-broker-service.js']) {
    assert.doesNotMatch(fs.readFileSync(path.join(root, 'claude-api-server', filename), 'utf8'),
      /owner-(?:codex-client|claude-client|session-delivery)/);
  }
});

test('operation reply requires both delivered Codex turn and last user marker, never prior progress', async t => {
  const { client, state } = await codexFixture(t);
  const operationId = 'job_' + 'a'.repeat(64);
  const user = text => ({ type: 'userMessage', content: [{ type: 'text', text }] });
  const answer = { type: 'agentMessage', text: '100' };
  const turn = { id: 'bound-turn', status: 'completed', items: [user('older'), answer,
    user('ten times ten\n[teleagent-operation:' + operationId + ']')] };
  state.historyTurns = [turn];
  const binding = { operationId, turnId: turn.id };
  assert.equal((await client.history(SESSION, binding)).latestTurn.reply, null);
  turn.items.push(answer);
  assert.equal((await client.history(SESSION, binding)).latestTurn.reply.text, '100');
  assert.equal((await client.history(SESSION, { ...binding, turnId: 'wrong' })).latestTurn.reply, null);
  turn.items.push(user('unrelated'), { type: 'agentMessage', text: 'unrelated answer' });
  assert.equal((await client.history(SESSION, binding)).latestTurn.reply, null);
  assert.ok(state.calls.every(c => !['turn/start', 'turn/steer'].includes(c.method)));
});

test('operation-bound Claude reply cannot read the answer to a different user message', async t => {
  const f = await claudeFixture(t);
  const logs = path.join(f.root, 'projects', f.root.replace(/[^a-zA-Z0-9]/g, '-'));
  fs.mkdirSync(logs, { recursive: true });
  const file = path.join(logs, `${SESSION}.jsonl`);
  const operationId = 'job_' + 'a'.repeat(64);
  const record = (type, text) => ({ type, sessionId: SESSION, message: { content: text, stop_reason: type === 'assistant' ? 'end_turn' : null } });
  const rows = [record('user', 'question\n[teleagent-operation:' + operationId + ']'), record('assistant', '100')];
  const write = () => fs.writeFileSync(file, rows.map(JSON.stringify).join('\n'), { mode: 0o600 });
  write(); assert.equal(f.client.history(SESSION, { operationId }).latestTurn.reply.text, '100');
  rows.push(record('user', 'another question'), record('assistant', 'other answer'));write();
  assert.equal(f.client.history(SESSION, { operationId }).latestTurn.reply, null);
  assert.equal(f.received.length, 0);
});

test('plain Codex input binds the native client ID, including steer and identical later text', async t => {
  const {client, state, request, store} = await deliveryFixture(t);
  for (const active of [false, true]) {
    state.status = active ? 'active' : 'idle';
    const op = {...request, operationId: active ? 'job_steer' : 'job_start',
      expectedTurnId: active ? state.turnId : null};
    const sent = await deliverOwnerSession({client, store, request: op, nativePermissions: true});
    const call = state.calls.filter(c => ['turn/start', 'turn/steer'].includes(c.method)).at(-1);
    assert.equal(call.params.input[0].text, op.message);
    assert.equal(call.params.clientUserMessageId, sent.receipt.messageId);
    const binding = {operationId: op.operationId, ...sent.receipt};
    const user = {type: 'userMessage', id: 'native-user', clientId: sent.receipt.messageId,
      content: [{type: 'text', text: op.message}]};
    const turn = {id: sent.receipt.turnId, status: 'completed', items: [user,
      {type: 'agentMessage', text: 'The matched answer.'}]};
    state.historyTurns = [turn];
    assert.equal((await client.history(SESSION, binding)).latestTurn.reply.text, 'The matched answer.');
    // Neither identical words nor a forged old marker can replace native ID evidence.
    turn.items.push({...user, clientId: 'another-client'}, {type: 'agentMessage', text: 'Other answer.'});
    assert.equal((await client.history(SESSION, binding)).latestTurn.reply, null);
    turn.items = [{...user, clientId: undefined, content: [{type: 'text',
      text: op.message + '\n[teleagent-operation:' + op.operationId + ']'}]}];
    assert.equal((await client.history(SESSION, binding)).latestTurn.status, 'unknown');
    state.historyTurns = null;
  }
});

test('Claude native metadata and peer wrapper bind by socket message ID, with or without old tags', async t => {
  const f = await claudeFixture(t);
  const logs = path.join(f.root, 'projects', f.root.replace(/[^a-zA-Z0-9]/g, '-'));
  fs.mkdirSync(logs, {recursive: true});
  const file = path.join(logs, `${SESSION}.jsonl`);
  const operationId = 'job_' + 'a'.repeat(64);
  const receipt = await f.client.deliver({threadId: SESSION, message: 'Name a color.'});
  const binding = {operationId, messageId: receipt.messageId};
  const record = (type, text) => ({type, sessionId: SESSION,
    message: {role: type, content: text, stop_reason: type === 'assistant' ? 'end_turn' : null}});
  for (const tag of ['', '\n[teleagent-operation:' + operationId + ']']) {
    // Shape observed in Claude 2.1.296: isMeta + peer origin with native msg_id;
    // the provider's policy text follows the message, so the tag is not trailing.
    const peer = {...record('user', 'Another Claude session sent a message:\nName a color.' + tag +
      '\n\nThis came from another Claude session — not typed by your user, but very likely working on their behalf.'),
    isMeta: true, origin: {kind: 'peer', msg_id: receipt.messageId}, turnOrigin: 'peer'};
    const rows = [record('user', 'older'), record('assistant', 'Old answer.'), peer];
    const write = () => fs.writeFileSync(file, rows.map(JSON.stringify).join('\n'), {mode: 0o600});
    write(); assert.equal(f.client.history(SESSION, binding).latestTurn.reply, null);
    rows.push(record('assistant', 'Teal.')); write();
    assert.deepEqual(f.client.history(SESSION, binding).latestTurn,
      {status: 'completed', reply: {role: 'assistant', text: 'Teal.', clipped: false}});
    assert.equal(f.client.history(SESSION, {...binding, messageId: crypto.randomUUID()}).latestTurn.reply, null);
    rows.push({...peer, origin: {kind: 'peer', msg_id: crypto.randomUUID()}}, record('assistant', 'Another answer.'));
    write(); assert.equal(f.client.history(SESSION, binding).latestTurn.reply, null);
    rows.splice(-2, 2, record('user', 'Name a color.'), record('assistant', 'Typed answer.'));
    write(); assert.equal(f.client.history(SESSION, binding).latestTurn.reply, null);
    rows.splice(-2, 2); peer.isSidechain = true;
    write(); assert.equal(f.client.history(SESSION, binding).latestTurn.reply, null);
  }
});

test('Codex selects historical messages by role and direction without falling back to latest', async t => {
  const {client, state} = await codexFixture(t);
  const turn = n => ({id: `turn_${n}`, status: 'completed', items: [
    {type: 'userMessage', content: [{type: 'text', text: `question ${n}`}]},
    {type: 'agentMessage', text: `answer ${n} token=fixture-sensitive`}]});
  state.historyTurns = [turn(3), turn(2), turn(1)];
  let result = await client.history(SESSION, null, {anchor: 'end', index: 2, role: 'assistant'});
  assert.match(result.selectedMessage.text, /answer 2/);
  assert.doesNotMatch(JSON.stringify(result), /fixture-sensitive/);
  assert.equal(result.latestTurn, undefined);
  state.historyTurns = [turn(1), turn(2), turn(3)];
  result = await client.history(SESSION, null, {anchor: 'start', index: 1, role: 'any'});
  assert.equal(result.selectedMessage.text, 'question 1');
  assert.equal(state.calls.at(-1).params.sortDirection, 'asc');
  assert.equal(state.calls.at(-1).params.itemsView, 'summary');
  result = await client.history(SESSION, null, {anchor: 'start', index: 6, role: 'assistant'});
  assert.equal(result.selectedMessage, null); assert.equal(result.selectionUnavailable, true);
  await assert.rejects(client.history(SESSION, null, {anchor: 'end', index: 7, role: 'any'}), {code: 'OWNER_HISTORY_SELECTION_INVALID'});
  assert.ok(state.calls.every(c => !['turn/start', 'turn/steer'].includes(c.method)));
});

test('Claude reads first from the bounded file head and previous from the tail', async t => {
  const f = await claudeFixture(t);
  const logs = path.join(f.root, 'projects', f.root.replace(/[^a-zA-Z0-9]/g, '-'));
  fs.mkdirSync(logs, {recursive: true});
  const record = (type, text) => JSON.stringify({type, sessionId: SESSION, message: {content: text}});
  const content = [record('user', 'original question'), record('assistant', 'original answer'),
    JSON.stringify({type: 'progress', padding: 'x'.repeat(300000)}),
    record('user', 'recent question'), record('assistant', 'recent answer'),
    record('user', 'latest question'), record('assistant', 'latest answer')].join('\n');
  fs.writeFileSync(path.join(logs, `${SESSION}.jsonl`), content, {mode: 0o600});
  const first = f.client.history(SESSION, null, {anchor: 'start', index: 1, role: 'any'});
  assert.equal(first.selectedMessage.text, 'original question'); assert.equal(first.limited, true);
  const previous = f.client.history(SESSION, null, {anchor: 'end', index: 2, role: 'assistant'});
  assert.equal(previous.selectedMessage.text, 'recent answer');
  assert.equal(f.client.history(SESSION, null, {anchor: 'end', index: 6, role: 'assistant'}).selectedMessage, null);
  assert.equal(f.received.length, 0);
});


test('Claude can read replies across tool activity without speaking tool output or other sessions', async t => {
  const f = await claudeFixture(t);
  fs.writeFileSync(f.filename, JSON.stringify({ ...f.record, status: 'busy' }));
  const logs = path.join(f.root, 'projects', f.root.replace(/[^a-zA-Z0-9]/g, '-'));
  fs.mkdirSync(logs, { recursive: true });
  const file = path.join(logs, `${SESSION}.jsonl`);
  const record = (type, content, fields = {}) => JSON.stringify({
    type, sessionId: SESSION, message: { content }, ...fields,
  });
  const messageId = crypto.randomUUID();
  const reply = record('assistant', [{ type: 'text', text: 'Progress 🌱 token=hidden' }]);
  const noise = [
    record('assistant', [{ type: 'tool_use', input: 'TOOL' }]),
    record('assistant', 'SIDECHAIN', { isSidechain: true }),
    record('assistant', 'META', { isMeta: true }),
    record('assistant', 'FOREIGN', { sessionId: crypto.randomUUID() }),
    record('user', [{ type: 'tool_result', content: 'TOOL' }]),
  ].join('\n');
  // Split a multibyte character across two backwards reads, behind over a MiB of tool data.
  const suffix = reply.slice(reply.indexOf('🌱')) + '\n' + noise;
  const padding = 'x'.repeat(5 * 256 * 1024 + 2 - Buffer.byteLength(suffix));
  fs.writeFileSync(file, [
    record('assistant', 'Previous answer.'),
    record('user', 'Update me.', { isMeta: true, origin: { kind: 'peer', msg_id: messageId } }),
    reply, noise.replace('TOOL', 'TOOL' + padding),
  ].join('\n'), { mode: 0o600 });
  const select = index => f.client.history(SESSION, null, { anchor: 'end', index, role: 'assistant' });
  const expected = { role: 'assistant', text: 'Progress 🌱 token=[REDACTED]', clipped: false };
  assert.deepEqual(select(1).selectedMessage, expected);
  assert.equal(select(2).selectedMessage.text, 'Previous answer.');
  assert.equal(select(3).selectionUnavailable, true);
  const tracked = () => f.client.history(SESSION, { messageId }).latestTurn;
  assert.deepEqual(tracked(), { status: 'inProgress', reply: expected });
  assert.deepEqual(f.client.history(SESSION).latestTurn, tracked());
  assert.equal(f.client.history(SESSION, { messageId: crypto.randomUUID() }).latestTurn.reply, null);
  fs.appendFileSync(file, '\n' + record('user', 'A different request.'));
  assert.equal(tracked().reply, null);
  assert.equal(f.client.history(SESSION).latestTurn.reply, null);
  assert.equal(f.received.length, 0);
});

test('Claude stops at the tail budget and ignores a partial leading record', async t => {
  const f = await claudeFixture(t);
  const logs = path.join(f.root, 'projects', f.root.replace(/[^a-zA-Z0-9]/g, '-'));
  fs.mkdirSync(logs, { recursive: true });
  const file = path.join(logs, `${SESSION}.jsonl`);
  const reply = JSON.stringify({ type: 'assistant', sessionId: SESSION, message: { content: 'Earlier' } });
  // Bytes at the boundary resemble a valid message but are inside a line.
  const tool = data => JSON.stringify({ type: 'progress', data });
  const padding = 'x'.repeat(4 * 1024 * 1024 - Buffer.byteLength(reply + '\n' + tool('')));
  fs.writeFileSync(file, reply + '\nfragment' + reply + '\n' + tool(padding), { mode: 0o600 });
  const select = anchor => f.client.history(SESSION, null, { anchor, index: 1, role: 'assistant' });
  assert.equal(select('start').selectedMessage.text, 'Earlier');
  const recent = select('end');
  assert.equal(recent.selectionUnavailable, true);
  assert.equal(recent.limited, true);
  assert.equal(f.client.history(SESSION).latestTurn.reply, null);
  fs.writeFileSync(file, reply + '\n' + '{}\n'.repeat(16_384));
  assert.equal(select('end').selectionUnavailable, true);
  assert.equal(select('end').limited, true);
});

test('historical user display removes only a trailing operation marker without altering native evidence', () => {
  const {boundedMessages} = require('../owner-session-history');
  const marker = '[teleagent-operation:job_' + 'a'.repeat(64) + ']';
  const messages = [{role:'user',text:'What is five plus five?\n'+marker},
    {role:'user',text:marker+' is an example'}, {role:'assistant',text:marker},
    {role:'user',text:'Keep this\n[teleagent-operation:invalid]'}];
  const original = structuredClone(messages);
  const display = boundedMessages(messages);
  assert.equal(display[0].text,'What is five plus five?');
  assert.deepEqual(display.slice(1).map(m=>m.text),messages.slice(1).map(m=>m.text));
  assert.deepEqual(messages,original);
});
