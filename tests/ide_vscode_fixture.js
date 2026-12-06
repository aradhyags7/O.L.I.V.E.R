'use strict';
// Test adapter for VS Code's public API. No editor window or user files are used.
const fs = require('node:fs');
const path = require('node:path');

function fixture(root) {
  const events = {}, docs = [], logs = [];
  const event = name => fn => { (events[name] ||= []).push(fn); return {dispose() { events[name] = events[name].filter(f => f !== fn); }}; };
  const emit = (name, data) => (events[name] || []).forEach(fn => fn(data));
  const uri = file => ({scheme: 'file', fsPath: path.resolve(file)});
  class Position { constructor(line, character) { this.line = line; this.character = character; } }
  class Range { constructor(a, b, c, d) { this.start = typeof a === 'number' ? new Position(a, b) : a; this.end = typeof a === 'number' ? new Position(c, d) : b; } }
  class Document {
    constructor(file, text) { this.uri = uri(file); this.text = text; this.version = 1; this.isDirty = false; this.languageId = 'plaintext'; this.saveOK = true; }
    get lineCount() { return this.text.split('\n').length; }
    positionAt(index) { const lines = this.text.slice(0, index).split('\n'); return new Position(lines.length - 1, lines.at(-1).length); }
    offsetAt(p) { return this.text.split('\n').slice(0, p.line).reduce((n, s) => n + s.length + 1, 0) + p.character; }
    getText(range) { return range ? this.text.slice(this.offsetAt(range.start), this.offsetAt(range.end)) : this.text; }
    async save() { if (!this.saveOK) return false; fs.mkdirSync(path.dirname(this.uri.fsPath), {recursive: true}); fs.writeFileSync(this.uri.fsPath, this.text); this.isDirty = false; return true; }
    edit(text) { this.text = text; this.isDirty = true; this.version++; }
  }
  class WorkspaceEdit {
    constructor() { this.edits = []; }
    replace(uri, range, text) { this.edits.push({type: 'replace', uri, text}); }
    createFile(uri) { this.edits.push({type: 'create', uri}); }
    insert(uri, position, text) { this.edits.push({type: 'replace', uri, text}); }
    deleteFile(uri) { this.edits.push({type: 'delete', uri}); }
  }
  const folder = {uri: uri(root), name: path.basename(root), index: 0};
  const vscode = {
    Uri: {file: uri}, Position, Range, WorkspaceEdit,
    Location: class { constructor(uri, range) { this.uri = uri; this.range = range; } },
    SourceBreakpoint: class { constructor(location) { this.location = location; this.id = Math.random().toString(); } },
    workspace: {
      workspaceFolders: [folder], textDocuments: docs, isTrusted: true,
      onDidChangeWorkspaceFolders: event('folders'),
      getWorkspaceFolder: () => folder,
      getConfiguration: () => ({get: () => [{name: 'Test debug', type: 'test', request: 'launch'}]}),
      async openTextDocument(uri) {
        let doc = docs.find(d => d.uri.fsPath === uri.fsPath);
        if (!doc) { doc = new Document(uri.fsPath, fs.readFileSync(uri.fsPath, 'utf8')); docs.push(doc); }
        if (vscode.openHook) await vscode.openHook(doc);
        return doc;
      },
      async applyEdit(batch) {
        if (vscode.rejectApply) return false;
        for (const edit of batch.edits) {
          if (edit.type === 'create') { fs.mkdirSync(path.dirname(edit.uri.fsPath), {recursive: true}); fs.writeFileSync(edit.uri.fsPath, '', {flag: 'wx'}); docs.push(new Document(edit.uri.fsPath, '')); }
          if (edit.type === 'delete') { fs.unlinkSync(edit.uri.fsPath); const i = docs.findIndex(d => d.uri.fsPath === edit.uri.fsPath); if (i >= 0) docs.splice(i, 1); }
          if (edit.type === 'replace') { const doc = await vscode.workspace.openTextDocument(edit.uri); doc.edit(edit.text); }
        }
        return true;
      }
    },
    window: {state: {focused: true}, activeTextEditor: null, onDidChangeWindowState: event('focus'), createOutputChannel: () => ({append: s => logs.push(s), appendLine: s => logs.push(s), show() { vscode.outputShown = true; }, dispose() {}}), async showTextDocument(document, opts) { this.activeTextEditor = {document, selection: opts.selection}; }},
    languages: {getDiagnostics: () => vscode.diagnostics || []},
    tasks: {onDidEndTaskProcess: event('taskProcess'), onDidEndTask: event('taskEnd'), async fetchTasks() { return vscode.taskList || []; }, async executeTask(task) { if (vscode.taskError) throw new Error('task launch failed'); return {task, terminate() { emit('taskEnd', {execution: this}); }}; }},
    debug: {
      activeDebugSession: null, onDidTerminateDebugSession: event('debugEnd'),
      registerDebugAdapterTrackerFactory(type, factory) { vscode.trackerFactory = factory; return {dispose() {}}; },
      async startDebugging(folder, name) { const session = {id: 'test-session', name, workspaceFolder: folder}; this.activeDebugSession = session; vscode.tracker = vscode.trackerFactory.createDebugAdapterTracker(session); return true; },
      async stopDebugging(session) { emit('debugEnd', session); this.activeDebugSession = null; },
      addBreakpoints(points) { vscode.breakpoints = points; }
    },
    emit, logs
  };
  return vscode;
}

module.exports = {fixture};
// Used by the Python integration test: serve a disposable project over real HTTP.
if (require.main === module) {
  const {createBridge} = require('../integrations/vscode/bridge');
  const bridge = createBridge(fixture(process.argv[2]), {sessionDir: process.argv[3]});
  bridge.start().then(() => process.stdout.write(bridge.descriptor + '\n')).catch(error => { process.stderr.write(error.stack); process.exit(1); });
  process.stdin.resume(); process.stdin.on('data', () => { bridge.dispose(); process.exit(0); });
}
