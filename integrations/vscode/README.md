# JARVIS IDE Bridge

Connects the existing JARVIS coding agent to VS Code through its editor APIs.
No clicks, typing simulation or repeated checking dialogs are required.

## Install once

From the JARVIS repository root:

```powershell
.\venv\Scripts\python.exe integrations/vscode/package_extension.py
code --install-extension output/ide/jarvis-ide-bridge-0.1.0.vsix
```

Open a project folder in VS Code. If this window was already open during
installation, run **Developer: Reload Window** once. Restart JARVIS after adding
the Python action so its tool list includes `ide_control`. The extension connects
automatically after startup. No API key or additional Python package is needed.

## Use from JARVIS

Examples:

- “Read the file I'm editing and explain the selected code.”
- “Fix this bug in the project open in VS Code.”
- “What errors are in the Problems panel?”
- “Run this project's tests and tell me which ones failed.”
- “List this project's debug configurations, then start the Python configuration.”
- “Set a breakpoint on line 20 of app.py.”

`ide_control` supports active file/selection, unsaved text, file reads/opening,
Problems diagnostics, version-checked buffer edits, saving, executable runs,
existing VS Code tasks and configured debuggers. `code` delegates to the existing
background coding agent; `dev_agent` also resolves a connected project when no
folder was attached. An uploaded or explicitly named folder still takes priority.

Runs return a job ID immediately. JARVIS polls that job for captured stdout,
stderr and the observed exit code. Running, timed out and unconfirmed jobs are
never reported as passed. Existing VS Code tasks report their process exit event;
their terminal text is not exposed by this bridge. Debug output is collected from
adapters for JARVIS-started sessions; a session ending without an exit event
remains unconfirmed. A missing launch configuration or debugger must be set up in
VS Code before debugging that project.

## Preserve your work

The coding agent refuses to start against a connected project with unsaved files.
It compares each file against the original snapshot before writing, uses the
editor while connected, and stops rather than falling back to disk if the
connection fails. Finish or save current edits before asking it to change files.
Direct buffer edits require the exact editor version and text hash from a fresh
read. They leave the buffer unsaved unless saving was explicitly requested.
An already dirty buffer is never automatically saved by an apply request.

Existing files are backed up under `.jarvis_backup/`. The coding agent's normal
“undo” restores its changes, skipping files that have newer or unsaved work.
Direct editor edits participate in VS Code undo and also keep disk backups.
Saving can invoke your existing VS Code formatters or save hooks.

## Connection and scope

The extension uses authenticated HTTP bound only to `127.0.0.1` on an ephemeral
port. Short-lived connection descriptors live in
`%USERPROFILE%\.jarvis\ide\sessions` (or `~/.jarvis/ide/sessions`). Credentials
are kept out of model responses and the project. Browser-origin requests are
rejected. JARVIS chooses the most recently focused project; if multiple roots
have equal focus evidence, it requires a project path instead of guessing.

Editor operations are limited to the selected local project. Common secret
files, Git internals, dependency folders and backups are excluded from reads
and edits. Changes and execution require VS Code workspace trust. Commands run
as your local user and can have the effects of any program you ask JARVIS to run;
this connection is not an operating-system sandbox. No remote browser service,
public port or arbitrary VS Code command execution endpoint is created.

The first supported IDE is local VS Code. Remote SSH/WSL workspaces and other
editors need their own transport/integration. Breakpoints and debugging use
existing language extensions; this bridge does not install a debugger.

VS Code command palette:

- **JARVIS: Show IDE Connection** — display the connection status when requested.
- **JARVIS: Disconnect IDE** — stop access and remove the connection descriptor.
- **JARVIS: Connect IDE** — reconnect this window.

The disconnect command stops new IDE requests. Already launched processes keep
running until stopped by their job action or until the extension is unloaded.

## Development checks

```powershell
node --test tests/test_ide_bridge.js
.\venv\Scripts\python.exe -m unittest discover -s tests -p test_ide_bridge.py -v
```
