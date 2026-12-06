'use strict';

const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const http = require('node:http');
const crypto = require('node:crypto');
const {spawn} = require('node:child_process');

const hash = text => crypto.createHash('sha256').update(text).digest('hex');
const inside = (file, root) => { const rel = path.relative(root, file); return !rel.startsWith('..' + path.sep) && rel !== '..' && !path.isAbsolute(rel); };
const protectedPath = rel => /(^|[/\\])(\.git|\.codex|\.aws|node_modules|venv|\.venv|\.jarvis_backup)([/\\]|$)/i.test(rel)
  || /(^|[/\\])(\.env(\..*)?|id_(rsa|ed25519).*|.*\.(pem|key|pfx|p12)|.*(secret|credential|password|token|api[_-]?keys?).*\.(json|ya?ml|ini|toml|txt))$/i.test(rel);

function canonical(file) {
  let parent = path.resolve(file), tail = [];
  while (!fs.existsSync(parent)) { tail.unshift(path.basename(parent)); const next = path.dirname(parent); if (next === parent) throw new Error('Invalid path.'); parent = next; }
  return path.join(fs.realpathSync(parent), ...tail);
}

function createBridge(vscode, options = {}) {
  const sessionDir = options.sessionDir || process.env.JARVIS_IDE_SESSION_DIR || path.join(os.homedir(), '.jarvis', 'ide', 'sessions');
  const id = crypto.randomUUID(), token = crypto.randomBytes(32).toString('hex');
  const descriptor = path.join(sessionDir, id + '.json');
  const output = vscode.window.createOutputChannel('JARVIS');
  const jobs = new Map(), ownedDebug = new Map(), disposables = [];
  let server, heartbeat, enabled = false, pendingDebug, lastFocus = vscode.window.state.focused ? Date.now() : 0, mutation = Promise.resolve();

  const folders = () => (vscode.workspace.workspaceFolders || []).filter(f => f.uri.scheme === 'file').map(f => canonical(f.uri.fsPath));
  function rootFor(raw) {
    if (typeof raw !== 'string' || !raw) throw new Error('A project path is required.');
    const root = canonical(raw);
    if (!fs.statSync(root).isDirectory() || !folders().some(base => inside(root, base))) throw new Error('This project is not open in this IDE window.');
    if (root === path.parse(root).root || root === canonical(os.homedir())) throw new Error('Choose a project folder, not a drive or home directory.');
    return root;
  }
  function fileFor(raw, root) {
    if (typeof raw !== 'string' || !raw || raw.includes('\0')) throw new Error('A file path is required.');
    const file = canonical(path.isAbsolute(raw) ? raw : path.join(root, raw));
    if (!inside(file, root) || file === root || protectedPath(path.relative(root, file))) throw new Error('That file is outside the project or protected.');
    return file;
  }
  const trust = () => { if (!vscode.workspace.isTrusted) throw new Error('Trust this project in VS Code before editing or running code.'); };
  const documentFor = file => vscode.workspace.textDocuments.find(d => d.uri.scheme === 'file' && canonical(d.uri.fsPath) === file);
  const safeDocs = root => vscode.workspace.textDocuments.filter(d => d.uri.scheme === 'file' && inside(canonical(d.uri.fsPath), root) && !protectedPath(path.relative(root, canonical(d.uri.fsPath))));
  function summary(document) { return {path: document.uri.fsPath, version: document.version, dirty: document.isDirty, language: document.languageId, hash: hash(document.getText())}; }
  function details(document, editor) {
    const text = document.getText();
    if (text.length > 200000) throw new Error('The file is too large for an editor read; choose a smaller file.');
    const result = {...summary(document), text};
    if (editor && editor.document === document) result.selection = {start: {line: editor.selection.start.line + 1, column: editor.selection.start.character + 1}, end: {line: editor.selection.end.line + 1, column: editor.selection.end.character + 1}, text: document.getText(editor.selection).slice(0, 30000)};
    return result;
  }
  function append(job, text) { job.output = (job.output + text).slice(-65536); output.append(text); }
  function reserve(kind) {
    if ([...jobs.values()].filter(j => j.state === 'running').length >= 4) throw new Error('Four IDE jobs are already running.');
    if (jobs.size >= 100) { const old = [...jobs].find(([,j]) => j.state !== 'running'); if (old) jobs.delete(old[0]); }
    const job = {id: crypto.randomUUID(), kind, state: 'running', output: '', started: Date.now(), exit_code: null}; jobs.set(job.id, job); return job;
  }
  function publicJob(job) { const {child, execution, timer, ...data} = job; return data; }
  function command(program, args) {
    if (typeof program !== 'string' || !program || !Array.isArray(args) || args.some(a => typeof a !== 'string' || a.includes('\0')) || program.includes('\0')) throw new Error('Use an executable and a list of arguments.');
    if (process.platform === 'win32' && /^(npm|npx)(\.cmd)?$/i.test(path.basename(program))) {
      const beside = path.isAbsolute(program) && path.join(path.dirname(program), 'node.exe');
      const node = beside && fs.existsSync(beside) ? beside : (process.env.PATH || '').split(path.delimiter).map(p => path.join(p, 'node.exe')).find(p => fs.existsSync(p));
      const script = node && path.join(path.dirname(node), 'node_modules', 'npm', 'bin', path.basename(program).toLowerCase().startsWith('npx') ? 'npx-cli.js' : 'npm-cli.js');
      if (!script || !fs.existsSync(script)) throw new Error('The npm executable could not be resolved without a shell.');
      return [node, [script, ...args]];
    }
    if (/\.(cmd|bat)$/i.test(program)) throw new Error('Use an executable directly; shell scripts are not sent through cmd.exe.');
    return [program, args];
  }

  async function dispatch(body) {
    const root = rootFor(body.workspace), operation = body.operation;
    if (operation === 'status') return {connected: true, trusted: vscode.workspace.isTrusted, workspace: root, folders: folders(), dirty: safeDocs(root).filter(d => d.isDirty).map(d => d.uri.fsPath)};
    if (operation === 'context') {
      const editor = vscode.window.activeTextEditor;
      let active = null;
      if (editor && editor.document.uri.scheme === 'file') { try { fileFor(editor.document.uri.fsPath, root); active = details(editor.document, editor); } catch (_) {} }
      return {workspace: root, active, documents: safeDocs(root).map(summary), trusted: vscode.workspace.isTrusted};
    }
    if (operation === 'read' || operation === 'open') {
      const file = fileFor(body.path, root), document = await vscode.workspace.openTextDocument(vscode.Uri.file(file));
      if (operation === 'open') {
        const line = Math.max(0, Math.min(document.lineCount - 1, Number(body.line || 1) - 1));
        await vscode.window.showTextDocument(document, {preview: false, selection: new vscode.Range(line, 0, line, 0)});
      }
      return details(document, vscode.window.activeTextEditor);
    }
    if (operation === 'diagnostics') {
      const rows = [];
      for (const [uri, diagnostics] of vscode.languages.getDiagnostics()) {
        if (uri.scheme !== 'file') continue;
        try { fileFor(uri.fsPath, root); } catch (_) { continue; }
        if (body.path && canonical(fileFor(body.path, root)) !== canonical(uri.fsPath)) continue;
        for (const item of diagnostics) rows.push({path: uri.fsPath, line: item.range.start.line + 1, column: item.range.start.character + 1, severity: item.severity, message: item.message, source: item.source || ''});
      }
      return {items: rows.slice(0, 300), total: rows.length};
    }
    if (operation === 'apply') {
      trust();
      if (!Array.isArray(body.edits) || !body.edits.length || body.edits.length > 12) throw new Error('Supply between one and twelve file edits.');
      const planned = [], seen = new Set();
      for (const edit of body.edits) {
        const file = fileFor(edit.path, root);
        if (seen.has(file) || typeof edit.text !== 'string' || edit.text.length > 200000) throw new Error('Invalid or duplicate file edit.');
        seen.add(file);
        const exists = fs.existsSync(file), raw = exists ? fs.readFileSync(file) : null;
        const diskHash = raw === null ? null : hash(raw);
        const document = documentFor(file) || (exists ? await vscode.workspace.openTextDocument(vscode.Uri.file(file)) : null);
        if (edit.require_clean && document && document.isDirty) throw new Error('A target file has unsaved changes; it was not overwritten.');
        if (document && document.isDirty && body.save) throw new Error('An unsaved editor buffer is not automatically saved. Apply a version-checked edit without saving first.');
        if (Object.hasOwn(edit, 'expected_disk_hash') && edit.expected_disk_hash !== diskHash) throw new Error('A file changed on disk after it was read.');
        if (document && edit.expected_version !== undefined && edit.expected_version !== document.version) throw new Error('The editor version changed after it was read.');
        if (document && edit.expected_hash !== undefined && edit.expected_hash !== hash(document.getText())) throw new Error('The editor contents changed after they were read.');
        if (!Object.hasOwn(edit, 'expected_disk_hash') && !(document && typeof edit.expected_hash === 'string' && Number.isInteger(edit.expected_version))) throw new Error('Read the file first and provide its version and hash.');
        if (document && document.isDirty && !(edit.expected_version === document.version && edit.expected_hash === hash(document.getText()))) throw new Error('Unsaved edits need an exact editor version and hash.');
        planned.push({edit, file, document, diskHash, version: document && document.version});
      }
      // Re-check the whole batch after all asynchronous opens. Nothing in the
      // editor or on disk is changed until every precondition has passed.
      const batch = new vscode.WorkspaceEdit();
      const backup = path.join(root, '.jarvis_backup', 'ide', Date.now() + '-' + crypto.randomBytes(4).toString('hex'));
      for (const plan of planned) {
        const {edit, file, document, diskHash, version} = plan;
        const current = fs.existsSync(file) ? hash(fs.readFileSync(file)) : null;
        if (current !== diskHash || (document && document.version !== version) || (!document && documentFor(file))) throw new Error('The project changed while the edit was prepared.');
        if (diskHash !== null) { const copy = path.join(backup, path.relative(root, file)); fs.mkdirSync(path.dirname(copy), {recursive: true}); fs.copyFileSync(file, copy); }
        const uri = vscode.Uri.file(file);
        if (document) batch.replace(uri, new vscode.Range(document.positionAt(0), document.positionAt(document.getText().length)), edit.text);
        else { batch.createFile(uri, {overwrite: false}); batch.insert(uri, new vscode.Position(0, 0), edit.text); }
      }
      if (!await vscode.workspace.applyEdit(batch)) throw new Error('VS Code rejected the edit; no success was assumed.');
      const files = [];
      for (const plan of planned) {
        const document = await vscode.workspace.openTextDocument(vscode.Uri.file(plan.file));
        if (document.getText().replace(/\r\n/g, '\n') !== plan.edit.text.replace(/\r\n/g, '\n')) throw new Error('The buffer changed while the edit was applied; saving was stopped.');
        const saved = body.save ? await document.save() : false;
        files.push({...summary(document), saved, disk_hash: fs.existsSync(plan.file) ? hash(fs.readFileSync(plan.file)) : null});
      }
      return {applied: true, saved: Boolean(body.save) && files.every(f => f.saved && !f.dirty), files, backup};
    }
    if (operation === 'delete_created') {
      trust(); const file = fileFor(body.path, root), document = documentFor(file);
      if (document && document.isDirty) throw new Error('An unsaved buffer was kept; undo did not delete the file.');
      if (typeof body.expected_disk_hash !== 'string' || !fs.existsSync(file) || hash(fs.readFileSync(file)) !== body.expected_disk_hash) throw new Error('The file has newer changes; undo did not delete it.');
      const batch = new vscode.WorkspaceEdit(); batch.deleteFile(vscode.Uri.file(file), {recursive: false, ignoreIfNotExists: false});
      if (!await vscode.workspace.applyEdit(batch) || fs.existsSync(file)) throw new Error('The IDE did not confirm deletion.');
      return {deleted: true, path: file};
    }
    if (operation === 'save') {
      trust(); const file = fileFor(body.path, root), doc = documentFor(file);
      if (!doc || body.expected_version !== doc.version || body.expected_hash !== hash(doc.getText())) throw new Error('Read the current editor version before saving.');
      const saved = await doc.save();
      return {saved: saved && !doc.isDirty, file: summary(doc)};
    }
    if (operation === 'run') {
      trust(); if (safeDocs(root).some(d => d.isDirty)) throw new Error('Save the project buffers before running disk-based code.');
      const [program, args] = command(body.program, body.args || []), job = reserve('process');
      job.workspace = root;
      const child = spawn(program, args, {cwd: root, shell: false, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe']});
      job.child = child; job.pid = child.pid || null;
      child.stdout.on('data', chunk => append(job, chunk.toString())); child.stderr.on('data', chunk => append(job, chunk.toString()));
      child.on('error', error => { job.state = 'failed'; append(job, error.message); });
      child.on('close', (code, signal) => { clearTimeout(job.timer); job.exit_code = code; job.signal = signal; job.state = job.timed_out ? 'timed_out' : signal ? 'stopped' : code === 0 ? 'done' : 'failed'; job.finished = Date.now(); });
      const requested = Number(body.timeout || 60);
      const limit = Number.isFinite(requested) ? Math.max(1, Math.min(300, requested)) : 60;
      job.timer = setTimeout(() => { if (job.state === 'running') { job.timed_out = true; child.kill(); } }, limit * 1000);
      job.timer.unref();
      return publicJob(job);
    }
    if (operation === 'job' || operation === 'stop_job') {
      const job = jobs.get(body.job_id);
      if (!job || job.workspace !== root) throw new Error('No matching JARVIS job in this project.');
      if (operation === 'stop_job' && job.state === 'running') {
        if (job.child) job.child.kill();
        if (job.execution) job.execution.terminate();
        const session = vscode.debug.activeDebugSession;
        if (job.kind === 'debug' && session && session.id === job.session_id) await vscode.debug.stopDebugging(session);
      }
      return publicJob(job);
    }
    if (operation === 'tasks' || operation === 'run_task') {
      const available = (await vscode.tasks.fetchTasks()).filter(t => t.scope && t.scope.uri && canonical(t.scope.uri.fsPath) === root);
      if (operation === 'tasks') return {tasks: available.map(t => ({name: t.name, source: t.source}))};
      trust(); const task = available.find(t => t.name === body.name);
      if (!task) throw new Error('No task with that name in this project.');
      if (safeDocs(root).some(d => d.isDirty)) throw new Error('Save editor buffers before running a project task.');
      const job = reserve('task'); job.workspace = root; job.output_available = false;
      try { job.execution = await vscode.tasks.executeTask(task); }
      catch (error) { job.state = 'failed'; append(job, error.message); job.finished = Date.now(); }
      return publicJob(job);
    }
    if (operation === 'debug_configs') return {configurations: (vscode.workspace.getConfiguration('launch', vscode.Uri.file(root)).get('configurations') || []).map(c => c.name)};
    if (operation === 'start_debug') {
      trust(); const config = (vscode.workspace.getConfiguration('launch', vscode.Uri.file(root)).get('configurations') || []).find(c => c.name === body.name);
      if (!config) throw new Error('Choose an existing launch configuration.');
      if (safeDocs(root).some(d => d.isDirty)) throw new Error('Save editor buffers before debugging disk-based code.');
      if (pendingDebug) throw new Error('A JARVIS debugger start is already pending.');
      const folder = vscode.workspace.getWorkspaceFolder(vscode.Uri.file(root));
      pendingDebug = {root, name: body.name};
      let started;
      try { started = await vscode.debug.startDebugging(folder, body.name); }
      finally { pendingDebug = null; }
      if (!started) throw new Error('The debugger did not start.');
      const session = vscode.debug.activeDebugSession;
      if (!session || session.name !== body.name || !session.workspaceFolder || canonical(session.workspaceFolder.uri.fsPath) !== root) return {state: 'unverified', requested: true};
      ownedDebug.set(session.id, root);
      const job = [...jobs.values()].find(j => j.session_id === session.id);
      return {state: 'started', session_id: session.id, name: session.name, ...(job ? {id: job.id} : {})};
    }
    if (operation === 'stop_debug') {
      const session = vscode.debug.activeDebugSession;
      if (!session || ownedDebug.get(session.id) !== root) throw new Error('No JARVIS-started debug session is active in this project.');
      await vscode.debug.stopDebugging(session); return {state: 'stop_requested', session_id: session.id};
    }
    if (operation === 'breakpoint') {
      trust(); const file = fileFor(body.path, root), line = Number(body.line);
      if (!Number.isInteger(line) || line < 1) throw new Error('A positive line number is required.');
      const point = new vscode.SourceBreakpoint(new vscode.Location(vscode.Uri.file(file), new vscode.Position(line - 1, 0)));
      vscode.debug.addBreakpoints([point]); return {added: true, path: file, line};
    }
    if (operation === 'output') { if (body.show) output.show(true); return {jobs: [...jobs.values()].filter(j => j.workspace === root).map(publicJob).slice(-10)}; }
    throw new Error('Unknown IDE operation.');
  }

  function publish() {
    if (!server || !server.listening) return;
    const data = {protocol: 1, id, port: server.address().port, token, folders: folders(), focused: vscode.window.state.focused, lastFocus, heartbeat: Date.now() / 1000};
    fs.mkdirSync(sessionDir, {recursive: true, mode: 0o700});
    const temp = descriptor + '.tmp'; fs.writeFileSync(temp, JSON.stringify(data), {mode: 0o600}); fs.renameSync(temp, descriptor);
  }
  async function start() {
    if (server && server.listening) return;
    enabled = true;
    server = http.createServer((req, res) => {
      const reply = (status, value) => { res.writeHead(status, {'Content-Type': 'application/json', 'Cache-Control': 'no-store'}); res.end(JSON.stringify(value)); };
      const auth = Buffer.from(req.headers.authorization || ''), expected = Buffer.from('Bearer ' + token);
      if (!enabled || !server || req.method !== 'POST' || req.url !== '/rpc' || req.headers.origin || req.headers.host !== '127.0.0.1:' + server.address().port || auth.length !== expected.length || !crypto.timingSafeEqual(auth, expected)) return reply(403, {ok: false, error: 'Unauthorised IDE request.'});
      const chunks = []; let size = 0;
      req.on('data', chunk => { size += chunk.length; if (size > 1000000) req.destroy(); else chunks.push(chunk); });
      req.on('end', () => {
        let body; try { body = JSON.parse(Buffer.concat(chunks).toString('utf8')); if (!body || typeof body !== 'object' || Array.isArray(body)) throw new Error(); } catch (_) { return reply(400, {ok: false, error: 'Invalid JSON request.'}); }
        const run = () => { if (!enabled) throw new Error('The IDE bridge is disconnected.'); return dispatch(body); };
        const write = ['apply', 'save', 'delete_created'].includes(body.operation);
        const result = write ? mutation.then(run) : run();
        if (write) mutation = result.catch(() => {});
        Promise.resolve(result).then(value => reply(200, {ok: true, result: value})).catch(error => reply(409, {ok: false, error: String(error.message).slice(0, 500)}));
      });
    });
    server.requestTimeout = 5000;
    await new Promise((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve); });
    publish(); heartbeat = setInterval(() => { try { publish(); } catch (error) { output.appendLine('Connection publication failed: ' + error.message); } }, 4000); heartbeat.unref();
  }
  function stop() { enabled = false; clearInterval(heartbeat); if (server) { server.close(); server.closeAllConnections(); } server = null; try { fs.unlinkSync(descriptor); } catch (_) {} }
  disposables.push(vscode.window.onDidChangeWindowState(event => { if (event.focused) lastFocus = Date.now(); try { publish(); } catch (_) {} }));
  disposables.push(vscode.workspace.onDidChangeWorkspaceFolders(() => { try { publish(); } catch (_) {} }));
  disposables.push(vscode.tasks.onDidEndTaskProcess(event => { for (const job of jobs.values()) if (job.execution === event.execution) { job.exit_code = event.exitCode; job.state = event.exitCode === undefined ? 'unverified' : event.exitCode === 0 ? 'done' : 'failed'; job.finished = Date.now(); } }));
  disposables.push(vscode.tasks.onDidEndTask(event => { for (const job of jobs.values()) if (job.execution === event.execution && job.state === 'running') { job.state = 'unverified'; job.finished = Date.now(); } }));
  disposables.push(vscode.debug.registerDebugAdapterTrackerFactory('*', {
    createDebugAdapterTracker(session) {
      if (!pendingDebug || session.name !== pendingDebug.name || !session.workspaceFolder || canonical(session.workspaceFolder.uri.fsPath) !== pendingDebug.root) return;
      let job;
      try { job = reserve('debug'); } catch (_) { return; }
      job.workspace = pendingDebug.root; job.session_id = session.id; ownedDebug.set(session.id, job.workspace);
      return {onDidSendMessage(message) {
        if (message.type !== 'event') return;
        if (message.event === 'output' && message.body && typeof message.body.output === 'string') append(job, message.body.output);
        if (message.event === 'exited') { job.exit_code = message.body && message.body.exitCode; job.state = job.exit_code === 0 ? 'done' : Number.isInteger(job.exit_code) ? 'failed' : 'unverified'; job.finished = Date.now(); }
        if (message.event === 'terminated' && job.state === 'running') { job.state = 'unverified'; job.finished = Date.now(); }
      }, onError(error) { append(job, error.message); job.state = 'failed'; job.finished = Date.now(); }};
    }
  }));
  disposables.push(vscode.debug.onDidTerminateDebugSession(session => { for (const job of jobs.values()) if (job.session_id === session.id && job.state === 'running') { job.state = 'unverified'; job.finished = Date.now(); } }));
  return {start, stop, descriptor, dispatch, get connected() { return enabled && Boolean(server && server.listening); }, dispose() { stop(); for (const job of jobs.values()) { clearTimeout(job.timer); if (job.child && job.state === 'running') job.child.kill(); } for (const disposable of disposables) disposable.dispose(); output.dispose(); }};
}

module.exports = {createBridge, canonical, inside, protectedPath};
