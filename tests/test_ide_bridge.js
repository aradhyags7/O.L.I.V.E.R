'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const http = require('node:http');
const crypto = require('node:crypto');
const {fixture} = require('./ide_vscode_fixture');
const {createBridge} = require('../integrations/vscode/bridge');
const hash = data => crypto.createHash('sha256').update(data).digest('hex');

function setup(t) {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'jarvis-ide-test-')), root = path.join(temp, 'project');
  fs.mkdirSync(root); fs.writeFileSync(path.join(root, 'one.txt'), 'original\n'); fs.writeFileSync(path.join(root, 'two.txt'), 'second\n');
  const vscode = fixture(root), bridge = createBridge(vscode, {sessionDir: path.join(temp, 'sessions')});
  t.after(() => { bridge.dispose(); fs.rmSync(temp, {recursive: true, force: true}); });
  return {temp, root, vscode, bridge, call: (operation, values = {}) => bridge.dispatch({workspace: root, operation, ...values})};
}
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function finished(call, id) { for (let i = 0; i < 150; i++) { const job = await call('job', {job_id: id}); if (job.state !== 'running') return job; await delay(20); } throw new Error('job did not finish'); }
function rpc(session, body, headers = {}) {
  return new Promise((resolve, reject) => {
    const req = http.request({host: '127.0.0.1', port: session.port, method: 'POST', path: '/rpc', headers: {Authorization: 'Bearer ' + session.token, ...headers}}, res => { let text = ''; res.on('data', chunk => text += chunk); res.on('end', () => resolve({status: res.statusCode, body: JSON.parse(text)})); });
    req.on('error', reject); req.end(typeof body === 'string' ? body : JSON.stringify(body));
  });
}

test('authenticated HTTP connection, malformed input, disconnect and reconnect', async t => {
  const {root, bridge} = setup(t); await bridge.start();
  const session = JSON.parse(fs.readFileSync(bridge.descriptor)); const body = {workspace: root, operation: 'status'};
  assert.equal(bridge.connected, true);
  assert.equal((await rpc(session, body)).body.result.connected, true);
  assert.equal((await rpc(session, body, {Authorization: 'Bearer wrong'})).status, 403);
  assert.equal((await rpc(session, body, {Origin: 'http://untrusted.test'})).status, 403);
  assert.equal((await rpc(session, body, {Host: 'untrusted.test'})).status, 403);
  assert.equal((await rpc(session, '{')).status, 400);
  assert.equal((await rpc(session, {...body, workspace: path.dirname(root)})).status, 409);
  bridge.stop(); assert.equal(fs.existsSync(bridge.descriptor), false); assert.equal(bridge.connected, false);
  await bridge.start(); assert.equal(bridge.connected, true);
});
test('context includes exact unsaved buffer, version, hash and selection', async t => {
  const {call, vscode} = setup(t); await call('open', {path: 'one.txt', line: 1});
  const doc = vscode.window.activeTextEditor.document; doc.edit('unsaved text');
  vscode.window.activeTextEditor.selection = new vscode.Range(0, 0, 0, 7);
  const {active} = await call('context');
  assert.equal(active.text, 'unsaved text'); assert.equal(active.dirty, true); assert.equal(active.version, 2); assert.equal(active.hash, hash('unsaved text')); assert.equal(active.selection.text, 'unsaved');
});
test('path traversal, symlinks, credentials and unrelated diagnostics stay outside access', async t => {
  const {call, root, temp, vscode} = setup(t); fs.writeFileSync(path.join(temp, 'outside.txt'), 'private'); fs.writeFileSync(path.join(root, '.env'), 'private');
  for (const file of ['../outside.txt', '.env', 'config/api_keys.json']) await assert.rejects(call('read', {path: file}), /outside|protected/);
  try { fs.symlinkSync(temp, path.join(root, 'link'), process.platform === 'win32' ? 'junction' : 'dir'); await assert.rejects(call('read', {path: 'link/outside.txt'}), /outside/); } catch (error) { if (error.code !== 'EPERM') throw error; }
  vscode.diagnostics = [[vscode.Uri.file(path.join(temp, 'outside.txt')), [{message: 'private'}]], [vscode.Uri.file(path.join(root, 'one.txt')), [{message: 'syntax', severity: 0, range: new vscode.Range(1, 2, 1, 3)}]]];
  assert.equal((await call('diagnostics')).items[0].line, 2); assert.equal((await call('diagnostics')).total, 1);
});
test('exact read permits edits; stale editor version and stale disk hash fail', async t => {
  const {call, root} = setup(t); const read = await call('read', {path: 'one.txt'});
  await assert.rejects(call('apply', {edits: [{path: 'one.txt', text: 'bad'}]}), /Read/);
  const edit = {path: 'one.txt', text: 'changed\n', expected_version: read.version, expected_hash: read.hash};
  const applied = await call('apply', {edits: [edit]}); assert.equal(applied.applied, true); assert.equal(applied.saved, false);
  assert.equal(fs.readFileSync(path.join(root, 'one.txt'), 'utf8'), 'original\n');
  await assert.rejects(call('apply', {edits: [edit]}), /version/);
  assert.equal(fs.readFileSync(path.join(applied.backup, 'one.txt'), 'utf8'), 'original\n');
  await assert.rejects(call('apply', {save: true, edits: [{path: 'two.txt', text: 'x', expected_disk_hash: 'stale'}]}), /disk/);
});
test('unsaved work requires exact buffer preconditions and is never auto-saved', async t => {
  const {call, vscode, root} = setup(t); await call('read', {path: 'one.txt'}); vscode.workspace.textDocuments[0].edit('user work');
  await assert.rejects(call('apply', {save: true, edits: [{path: 'one.txt', text: 'wrong', expected_disk_hash: hash('original\n'), require_clean: true}]}), /unsaved/);
  const read = await call('read', {path: 'one.txt'});
  const edit = {path: 'one.txt', text: 'user work plus fix', expected_hash: read.hash, expected_version: read.version};
  await assert.rejects(call('apply', {save: true, edits: [edit]}), /unsaved/);
  await call('apply', {edits: [edit]}); assert.equal(fs.readFileSync(path.join(root, 'one.txt'), 'utf8'), 'original\n');
  await assert.rejects(call('save', {path: 'one.txt', expected_hash: read.hash, expected_version: read.version}), /current/);
});
test('whole batch is checked before writes, including concurrent changes during async reads', async t => {
  const {call, vscode, root} = setup(t); const one = await call('read', {path: 'one.txt'});
  vscode.openHook = doc => { if (doc.uri.fsPath.endsWith('two.txt')) { vscode.workspace.textDocuments[0].edit('typed meanwhile'); vscode.openHook = null; } };
  await assert.rejects(call('apply', {save: true, edits: [{path: 'one.txt', text: 'x', expected_disk_hash: one.hash}, {path: 'two.txt', text: 'y', expected_disk_hash: hash('second\n')}]}), /changed/);
  assert.equal(fs.readFileSync(path.join(root, 'one.txt'), 'utf8'), 'original\n'); assert.equal(fs.readFileSync(path.join(root, 'two.txt'), 'utf8'), 'second\n');
});
test('new files, saved receipts and guarded deletion; newer dirty work survives undo', async t => {
  const {call, root, vscode} = setup(t); const file = path.join(root, 'sub', 'new.txt');
  const result = await call('apply', {save: true, edits: [{path: file, text: 'created\n', expected_disk_hash: null, require_clean: true}]}); assert.equal(result.saved, true); assert.equal(fs.readFileSync(file, 'utf8'), 'created\n');
  vscode.workspace.textDocuments.find(d => d.uri.fsPath === file).edit('new user work');
  await assert.rejects(call('delete_created', {path: file, expected_disk_hash: hash('created\n')}), /unsaved/);
  const doc = vscode.workspace.textDocuments.find(d => d.uri.fsPath === file); await doc.save();
  await assert.rejects(call('delete_created', {path: file, expected_disk_hash: hash('created\n')}), /newer/);
  await call('delete_created', {path: file, expected_disk_hash: hash('new user work')}); assert.equal(fs.existsSync(file), false);
});
test('failed save and rejected edit are never reported as saved', async t => {
  const {call, vscode, root} = setup(t); const read = await call('read', {path: 'one.txt'}); vscode.workspace.textDocuments[0].saveOK = false;
  const result = await call('apply', {save: true, edits: [{path: 'one.txt', text: 'buffer only', expected_hash: read.hash, expected_version: read.version}]});
  assert.equal(result.saved, false); assert.equal(result.files[0].dirty, true); assert.equal(fs.readFileSync(path.join(root, 'one.txt'), 'utf8'), 'original\n');
  vscode.rejectApply = true; await assert.rejects(call('apply', {edits: [{path: 'two.txt', text: 'x', expected_disk_hash: hash('second\n')}]}), /rejected/);
});
test('untrusted project allows observation and refuses mutations and execution', async t => {
  const {call, vscode} = setup(t); vscode.workspace.isTrusted = false;
  assert.equal((await call('status')).trusted, false); assert.equal((await call('read', {path: 'one.txt'})).text, 'original\n');
  for (const operation of ['apply', 'save', 'run', 'start_debug', 'breakpoint', 'delete_created']) await assert.rejects(call(operation, {}), /Trust/);
});
test('process output and observed success, failure, missing executable and timeout', async t => {
  const {call} = setup(t);
  let job = await call('run', {program: process.execPath, args: ['-e', 'console.log("verified"); console.error("stderr")']}); assert.equal(job.state, 'running');
  job = await finished(call, job.id); assert.equal(job.state, 'done'); assert.equal(job.exit_code, 0); assert.match(job.output, /verified/); assert.match(job.output, /stderr/);
  job = await finished(call, (await call('run', {program: process.execPath, args: ['-e', 'process.exit(7)']})).id); assert.equal(job.state, 'failed'); assert.equal(job.exit_code, 7);
  job = await finished(call, (await call('run', {program: 'jarvis-nonexistent-program-xyz', args: []})).id); assert.equal(job.state, 'failed'); assert.notEqual(job.exit_code, 0);
  job = await finished(call, (await call('run', {program: process.execPath, args: ['-e', 'setInterval(()=>{}, 1000)'], timeout: 1})).id); assert.equal(job.state, 'timed_out');
});
test('dirty buffers prevent running stale disk code and jobs are project-scoped', async t => {
  const {call, vscode, root, bridge} = setup(t); await call('read', {path: 'one.txt'}); vscode.workspace.textDocuments[0].edit('pending');
  await assert.rejects(call('run', {program: process.execPath, args: []}), /Save/);
  await vscode.workspace.textDocuments[0].save();
  const job = await call('run', {program: process.execPath, args: ['-e', 'console.log(1)']});
  fs.mkdirSync(path.join(root, 'nested')); await assert.rejects(bridge.dispatch({workspace: path.join(root, 'nested'), operation: 'job', job_id: job.id}), /matching/);
  await finished(call, job.id);
});
test('existing task exit events, failed launch and unknown completion stay truthful', async t => {
  const {call, vscode, root} = setup(t); vscode.taskList = [{name: 'test', source: 'workspace', scope: {uri: vscode.Uri.file(root)}}];
  assert.equal((await call('tasks')).tasks[0].name, 'test'); let job = await call('run_task', {name: 'test'}); assert.equal(job.output_available, false);
  const executions = []; const execute = vscode.tasks.executeTask; vscode.tasks.executeTask = async task => { const e = await execute(task); executions.push(e); return e; };
  job = await call('run_task', {name: 'test'}); vscode.emit('taskProcess', {execution: executions[0], exitCode: 2}); assert.equal((await call('job', {job_id: job.id})).state, 'failed');
  job = await call('run_task', {name: 'test'}); vscode.emit('taskEnd', {execution: executions[1]}); assert.equal((await call('job', {job_id: job.id})).state, 'unverified');
  vscode.taskError = true; assert.equal((await call('run_task', {name: 'test'})).state, 'failed');
});
test('configured debugging captures adapter output and only stops its own session', async t => {
  const {call, vscode} = setup(t); await assert.rejects(call('start_debug', {name: 'not configured'}), /existing/);
  const started = await call('start_debug', {name: 'Test debug'}); assert.equal(started.state, 'started');
  vscode.tracker.onDidSendMessage({type: 'event', event: 'output', body: {output: 'debug output\n'}});
  vscode.tracker.onDidSendMessage({type: 'event', event: 'exited', body: {exitCode: 0}});
  const job = await call('job', {job_id: started.id}); assert.equal(job.exit_code, 0); assert.match(job.output, /debug output/);
  await call('stop_debug'); await assert.rejects(call('stop_debug'), /No JARVIS/);
  vscode.debug.activeDebugSession = {id: 'user-session'}; await assert.rejects(call('stop_debug'), /No JARVIS/);
});
