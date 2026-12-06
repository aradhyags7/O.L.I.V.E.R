'use strict';
const vscode = require('vscode');
const {createBridge} = require('./bridge');

async function activate(context) {
  const bridge = createBridge(vscode);
  context.subscriptions.push(bridge);
  context.subscriptions.push(vscode.commands.registerCommand('jarvisBridge.start', () => bridge.start()));
  context.subscriptions.push(vscode.commands.registerCommand('jarvisBridge.stop', () => bridge.stop()));
  context.subscriptions.push(vscode.commands.registerCommand('jarvisBridge.status', async () => {
    const folders = vscode.workspace.workspaceFolders || [];
    const text = !bridge.connected ? 'JARVIS IDE bridge is disconnected. Run JARVIS: Connect IDE to reconnect.' : folders.length ? 'JARVIS IDE bridge is connected to this window. Code execution requires a trusted project.' : 'Open a project folder to connect JARVIS.';
    vscode.window.showInformationMessage(text);
  }));
  await bridge.start();
}

module.exports = {activate};
