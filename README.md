<p align="center">
  <img src="assets/brand/logo-mark.svg" alt="Accuretta" width="76" />
</p>

<h1 align="center">Accuretta</h1>

<p align="center">
  A local agent workspace built around models running on your own GPU.<br />
  Files, terminals, live previews, dictation, remote Mac control, and security tools in one window.
</p>

<p align="center">
  <a href="https://github.com/mkultraware/accuretta/releases/latest"><img src="https://img.shields.io/github/v/release/mkultraware/accuretta?style=flat-square&label=release&color=4a4ee8&labelColor=24292f" alt="Latest release" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-3b434d?style=flat-square&labelColor=24292f" alt="License: AGPL-3.0" /></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.10%2B-3b434d?style=flat-square&labelColor=24292f" alt="Python 3.10+" /></a>
  <a href="https://github.com/ggml-org/llama.cpp"><img src="https://img.shields.io/badge/engines-llama.cpp%20%7C%20Maya-3b434d?style=flat-square&labelColor=24292f" alt="Engines: llama.cpp and Project Maya" /></a>
  <a href="#reference"><img src="https://img.shields.io/badge/inference-100%25%20local-3b434d?style=flat-square&labelColor=24292f" alt="100% local inference" /></a>
</p>

<p align="center">
  <a href="https://github.com/mkultraware/accuretta/releases/latest"><img src="https://img.shields.io/badge/Download_Windows_Installer-4a4ee8?style=for-the-badge" alt="Download Windows Installer" /></a>
  <a href="#from-source-windows-macos-linux"><img src="https://img.shields.io/badge/Run_from_Source-24292f?style=for-the-badge" alt="Run from Source" /></a>
</p>

<p align="center">
  <a href="#built-for-local-models-not-bolted-onto-them">Highlights</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#measured-speeds">Measured speeds</a> ·
  <a href="#what-is-included">What is included</a> ·
  <a href="#reference">Reference</a> ·
  <a href="#license">License</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/docs/accuretta-windows-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="assets/docs/accuretta-windows.png" />
    <img src="assets/docs/accuretta-windows.png" alt="Accuretta running in dark and light themes: one window working through a plan, and one showing the finished page beside the chat." width="1100" />
  </picture>
</p>

Model weights, prompts, history, settings, and workspace files stay on the computer running the bridge. There is no hosted model account, frontend build step, npm dependency tree, or Electron shell. The core is static HTML, CSS, JavaScript, and one Python bridge you can inspect yourself.

## Built for local models, not bolted onto them

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>Hardware-aware tuning</strong><br />
      Reads each GGUF header and picks context size, GPU offload, KV cache types, and speculative decoding for your card, then verifies real speed at load time.
    </td>
    <td width="50%" valign="top">
      <strong>Quiet approvals that actually protect</strong><br />
      Asked 2.7 times per 100 actions in a replay of 1,686 real tool calls (97.0% auto). Hard stops block disabling Defender, deleting backups, leaking secrets, and running commands against addresses read from log files.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>Fast engines and instant first replies</strong><br />
      Runs <code>llama.cpp</code> and Project Maya with background prompt read-ahead. Time to the first word after loading drops under 0.5 seconds on an RTX 4090.
    </td>
    <td width="50%" valign="top">
      <strong>Long tasks without losing track</strong><br />
      Old turns fold into compact state notes, delta-only updates avoid needless prompt re-reads, verification debt stays tracked across compactions, and <code>/goal</code> runs keep working for hours.
    </td>
  </tr>
</table>

<p align="center">
  <img src="assets/docs/accuretta-at-work.gif" alt="Accuretta builds a small web page: a prompt goes in, the steps are ticked off as files are written and checks run, and the finished page opens beside the chat." width="1040" />
</p>

<p align="center"><em>From a prompt to a finished page. Recorded with a stand-in model; real speed depends on yours.</em></p>

## Quick start

### Windows installer (recommended)

Download `Accuretta-Setup-<version>.exe` from [GitHub Releases](https://github.com/mkultraware/accuretta/releases/latest) and run it. The installer bundles its own Python and desktop dependencies, with no admin prompt or separate Python install needed. Your chats, settings, and downloaded engines stay in `%LOCALAPPDATA%\Accuretta`, separate from the app files.

Launch Accuretta from the Start Menu. First-run setup inspects your PC, downloads the matching `llama.cpp` build and a model that fits your card, or uses existing GGUF models on disk.

### From source (Windows, macOS, Linux)

Requires Python 3.10 or newer ([python.org](https://www.python.org/downloads/)). On Windows, enable **Add Python to PATH** during installation.

```bash
git clone https://github.com/mkultraware/accuretta.git
cd accuretta
pip install -r requirements.txt
python bridge.py
```

The core bridge uses Python's standard library. `requirements.txt` adds image handling, desktop input, document parsing, code parsers, security analysis, and the Discord bridge; missing packages simply hide the affected tools. On Windows, you can also double-click `start.bat` to open the desktop window without a console. Browser mode serves at `http://localhost:8787` by default.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/docs/setup-wizard-dark.png" />
    <source media="(prefers-color-scheme: light)" srcset="assets/docs/setup-wizard.png" />
    <img src="assets/docs/setup-wizard.png" alt="Accuretta first-run setup: llama.cpp for NVIDIA cards, three recommended models with sizes, optional Linux sandbox, and Download and start button." width="820" />
  </picture>
</p>

<p align="center"><em>First-run setup downloads what is missing, tunes the model for your hardware, and resumes partial downloads if interrupted.</em></p>

## Measured speeds

Measured on one PC with an NVIDIA RTX 4090 (24 GB VRAM) and 32 GB of RAM.

| Model | Engine | Write | Read | Context |
| --- | --- | --- | --- | --- |
| Muse Glimmer 1.5 30B (Unsloth UD-IQ4_XS) | llama.cpp + DFlash-2 | 103 to 235 tok/s | ~3,400 tok/s | 400K+ |
| Mistral 5 Nano (GSQ-RCO IQ3_S) | Project Maya | 118 to 165 tok/s | 3,180 to 4,200 tok/s | 256K |
| Qwen4 35B-A3B (GSQ-RCO IQ3_S) | llama.cpp + MTP | 190 to 235 tok/s | ~5,600 tok/s | 262K |
| Inkling 2 Mini | Project Maya | ~150 tok/s | ~3,800 tok/s | 128K+ |

First-reply wait after loading drops from 7.3 to 0.5 seconds on Mistral 5 Nano and from 2.8 to 0.4 seconds on Muse Glimmer 1.5 with instruction read-ahead enabled. On Inkling 2 Mini, Project Maya runs at about 150 tok/s writing and 3,800 reading against roughly 55 and 400 on `llama.cpp`.

## What is included

| Area | What Accuretta does |
| --- | --- |
| Local model runtime | Finds GGUF files, launches `llama-server` or Project Maya, switches models, watches for crashes, and restores the last working configuration. |
| Hardware-aware tuning | Reads GGUF metadata and chooses context size, GPU offload, KV cache types, batching, and supported speculative decoding options. |
| Agent workspace | Reads and edits files, maps projects, finds symbols and references, checks syntax, runs tests, and works with Git. |
| Dictation (Windows) | Local English speech-to-text in the message box on CPU via Moonshine (`transcribe.cpp`). Works on desktop, browser, and phone over HTTPS. |
| Long tasks and memory | Compacts old history, preserves task state and verification debt, keeps full saved preferences and facts, and searches earlier chats. |
| Safe autonomy | Quiet Soft mode, bridge-enforced hard stops, and a high-contrast hold-to-run warning card when a command uses an address read from a log or data file. |
| Live building | Renders HTML beside the chat, saves preview versions, exposes source and diffs, and keeps the terminal and agent log visible. |
| Remote work and phone | Serves the UI over Tailscale HTTPS with iOS/Android lock screen notifications, and controls an allowlisted Mac over SSH. |
| Notch overlay (beta) | Always-on-top Windows and macOS island for monitoring runs, answering approvals, and sending prompts without switching windows. |
| Extensions and skills | Built-in MCP stdio client, Discord owner bridge with reaction approvals, and on-demand markdown skills in `skills/`. |
| Security and response | Scope-gated red-team flow, manual Blue Team Incident Response playbook, and Security overview with one-click read-only Investigate. |
| Local analysis | Inspects Windows events, network connections, PCAPs, APKs, native binaries, firmware, archives, YARA rules, and optional Ghidra decompilation. |

Tool availability depends on the operating system, optional packages, selected model, and permissions you grant. Accuretta reports missing capabilities instead of handing the model a tool guaranteed to fail.

## Reference

<details>
<summary><strong>Why Accuretta exists and current limits</strong></summary>

<br />

I got tired of renting AI. Cloud subscriptions changed limits, swapped models, and kept the useful controls behind somebody else's account. I already owned the GPU, so I wanted software that treated it like mine.

Accuretta started as the wiring between a GGUF file and `llama.cpp`. It grew because a chat box alone is not much of a workstation. A useful local model needs access to files, a way to prove its edits work, enough context to finish a long task, and a clear approval point before it touches the machine.

**Current limits:**

- Accuretta is built and maintained by one person, with rough edges and focused documentation.
- Output quality depends on the local model. A weak model with many tools can make a larger mess faster.
- The permission layer reduces accidental damage. It cannot judge whether an approved command is a good idea.
- Accuretta is a front end and tool harness for `llama.cpp` and Project Maya. It does not replace those engines.
- The live preview is useful for HTML work, though Accuretta is not a full source-code editor.
- Several analysis and desktop features require optional packages or external programs.

</details>

<details>
<summary><strong>Updating (Windows installer, Git clone, llama.cpp, and Maya engine)</strong></summary>

<br />

Accuretta notifies you when a new release is out:

- **Windows installer:** close Accuretta and run the new `Accuretta-Setup-<version>.exe`. It replaces only the app and bundled Python; your chats, settings, and downloaded engines in `%LOCALAPPDATA%\Accuretta` stay intact.
- **Git clone:** close Accuretta and run `git pull` (and `pip install -r requirements.txt` when a release adds packages).
- **Source zip:** unpack the new version into a new folder and copy your own files across: `data/`, plus `skills/`, `bridge_mcp_config.json`, and `email_plugin\email_config.json` if present.
- **llama.cpp (Windows):** open **Settings > Model > llama.cpp** (or click **Update llama.cpp** on the compatibility warning). Accuretta downloads the newest official release for your GPU backend, tests it, switches, and rolls back if your model fails to start. Custom folders update in place with the replaced build kept beside them (`llama.cpp` to `llama.cpp-b13489`).
- **Maya engine (Windows, eligible NVIDIA GPUs):** open **Settings > Model > Maya engine** to install or update the ready-made package in one click.

</details>

<details>
<summary><strong>Files, live previews, dictation, and saved memory</strong></summary>

<br />

**Following and reviewing a task.** Send extra instructions while the model works using the normal send button; updates enter at the next safe stopping point. Open chat search with **Ctrl+K** or **Cmd+K** to search saved messages, filenames, tool output, and errors. **Review changes** shows recorded diffs and supports undo for snapshotted edits. Follow-up suggestions appear as buttons below the newest reply; pressing one sends a visible user message and never grants approval for risky actions. To delete a session on a touch screen, hold its name in the sidebar and confirm.

**Dictation (Windows).** Press the microphone button in the message box to dictate and press it again or **Esc** to stop. First use downloads 314 MB (Moonshine streaming medium and `transcribe.cpp` 0.6.0 from fixed versions with verified checksums). Supported language is English. It runs on CPU (~620 MB RAM while active), never saves audio to disk, and works from a phone over Tailscale HTTPS.

**Saved memory.** New chats start with your saved preferences and facts whole, up to about 6,000 characters of each. Similar notes are updated in place instead of duplicated, and Accuretta no longer writes shutdown summaries. `search_memories` searches remaining notes plus matching passages from earlier chats.

**Live previews and verification debt.** IDE mode renders HTML beside the chat with versioned snapshots in an isolated preview frame. File edits add the path to task state until a recognised whole-project test run clears it, preserved across compaction and restarts so untested edits are not marked verified.

</details>

<details>
<summary><strong>Approvals, hidden-instruction guard, and audit records</strong></summary>

<br />

The approval layer runs inside the Python bridge, not in the system prompt, so the model cannot bypass it.

- **Soft mode:** allows routine reads, workspace writes, project-level deletes (with undo snapshots), local Git operations, project tests, and stopping programs Accuretta started itself. Explicit instructions in your own message ("push it", "kill the server") authorize matching actions; pasted text, questions, and follow-up suggestion clicks do not.
- **Medium and Hard modes:** Medium auto-approves normal workspace writes only. Hard prompts for every action.
- **Hard stops in every mode (including `/goal`):** deleting backups (shadow copies, recovery), exfiltrating private keys or saved passwords, and killing Accuretta's own process are refused. Turning off Windows Defender or the firewall, clearing event logs, and adding startup tasks, services, or admin accounts require a press-and-hold confirmation.
- **Hidden-instruction warning card:** when a command or web request targets an address read from a log file, email, or data file rather than your own message, Accuretta stops and shows a high-contrast reversed warning card (**Possible hidden instruction** / **Hold to run once**) across desktop chat, status strip, notch, lock screen push, and Discord.
- **`/goal` mode:** unanswered prompts time out after 90 seconds, skip the action, continue the run, and list skipped items in the final report.
- **Audit logs:** approval outcomes log to `data/approval_log.jsonl` and approved tool executions log to `data/action_audit.jsonl` (metadata and argument/result hashes only, never prompt text or raw command output).

</details>

<details>
<summary><strong>The Notch overlay (Windows and macOS, beta)</strong></summary>

<br />

A compact always-on-top window under the top edge of the screen shows agent status, presents approvals, and accepts prompts while the main window is minimized or on another display. It is started and closed by the bridge and uses the same approval layer and hold-to-approve gestures.

- Toggle with **Ctrl+Alt+N** on Windows (**Ctrl+Opt+N** on macOS) or by resting the pointer at the top bezel edge (disabled over full-screen apps).
- Three states: hidden, slim pill (dot-matrix A plus per-session status dots), and expanded panel with **Home**, **Chat**, and **New session** tabs.
- Keyboard shortcuts on approval cards: **Y** allows, **N** denies, **A** allows that category for the session where permitted, and **Esc** folds without answering.
- Drop images or files directly onto the island to attach or copy them into the workspace `Incoming` folder.

</details>

<details>
<summary><strong>Remote work over Tailscale, phone notifications, and paired Mac</strong></summary>

<br />

Accuretta can serve its UI over Tailscale Serve (`https://...ts.net`) without public port forwarding, restoring clipboard access and phone dictation over HTTPS.

**Lock screen notifications.** Enable **Settings > General > Lock screen notifications** on your phone to receive alerts for approvals and completed tasks longer than 40 seconds while away from the PC. iOS 16.4+ requires HTTPS and adding the site to the Home Screen.

**Working on a paired Mac from a Windows GPU PC:**

1. Install Tailscale on both machines on the same tailnet.
2. Enable Tailscale HTTPS in **Settings > Connections > Tailscale remote access**.
3. Turn on **System Settings > General > Sharing > Remote Login** on the Mac (and **Allow full disk access for remote users** for Desktop/Documents/Downloads access).
4. Select the Mac in Connections, enter its short account name and allowed folders, run the generated pairing command once in Mac Terminal, and verify.

The SSH key is restricted to your PC's Tailscale IP, file tools stay fenced inside allowed folders with symlink verification, large transfers use hash-verified chunked staging, and failed remote actions never fall back silently to the PC.

</details>

<details>
<summary><strong>Authorized red-team testing, Incident Response, and host analysis</strong></summary>

<br />

**Authorized red-team testing.** Disabled by default. Even when enabled, each chat requires a fresh target and scope allowlist before requests leave the bridge. The bridge enforces scope on HTTP requests, redirects, WebSockets, Playwright sessions (`rt_browser`), and Playwright MCP servers, keeps exploitation tools locked until a finding has verified evidence, and closes the mission when the report finishes. Findings stay candidates until receipts, reproduction, control checks, impact, and limitations pass review. Use only on systems you own or have written permission to assess.

**Blue Team Incident Response.** Load **+ > Playbooks > Blue team > Incident Response** to activate a manual response guide covering evidence preservation, scoping, containment, credential rotation, recovery, and reporting.

**Security overview and host analysis.** Scans the PC for listening ports, startup entries, Windows events, Defender detections, and agent-run commands. **Investigate** opens a read-only session checking signatures, services, connections, and history for a single entry. File analysis covers PCAP/PCAPNG, APK, PE/ELF/Mach-O, Squashfs firmware extraction, YARA scans, and optional `pyghidra`. The optional WSL2 Ubuntu distro disables Windows executable interop for convenience isolation (not malware containment; use a disposable VM with no host mounts for untrusted binaries).

</details>

<details>
<summary><strong>Persistent shells, desktop tools, MCP servers, and skills</strong></summary>

<br />

- **Persistent shells:** keep SSH, Python REPLs, debuggers, or database clients alive across turns in the shared Shell tab.
- **Desktop tools (Windows):** CPU-only UI Automation inspects ordinary apps without a vision model, with Pillow and `pyautogui` as optional screenshot/input fallbacks. All actions stay approval-gated.
- **MCP servers:** dependency-free stdio client configured from **MCP servers** in the top bar, Settings, or Ctrl+K (or by pasting a server JSON snippet in chat). Stored in `bridge_mcp_config.json` (gitignored).
- **Markdown skills:** drop `.md` files with YAML frontmatter (`name`, `description`, `budget`) into `skills/` and load them with `#` in the composer (16,000-character body cap, one active skill per chat). Includes built-in `code-driven-motion-graphics`.

```json
{
  "mcpServers": {
    "github": {
      "command": "npx.cmd",
      "args": ["-y", "@modelcontextprotocol/server-github"],
      "env": {
        "GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_example"
      }
    }
  }
}
```

</details>

<details>
<summary><strong>llama.cpp tuning, Project Maya, and model health</strong></summary>

<br />

**llama.cpp tuning.** Reads GGUF layer counts, attention layout, expert counts, KV dimensions, trained context, and vision metadata to size context, batching, GPU/MoE offload, KV quantization, flash attention, and speculative decoding. Each GGUF keeps its own saved config, with automatic crash recovery and explicit vision projector modes (`off`, `automatic`, `manual`).

**Project Maya (NVIDIA RTX 30/40/50, 20 GB+ VRAM, driver 580+).** Runs Mistral 5 Nano and Inkling 2 Mini on Project Maya's CUDA engine. On Windows, open **Settings > Model > Maya engine** and click **Install** to download the checksum-verified package from GitHub Releases. On Linux or custom builds, point `ACCURETTA_MAYA_DIR` at your checkout (which takes precedence over the packaged build).

**Model health advisor.** Stores content-free timing and reliability metrics per exact model setup (never prompt text, replies, or file paths). After 25+ turns across three sessions, **Use recommended settings** can apply measured improvements with a 10-turn comparison and one-click undo.

</details>

<details>
<summary><strong>Privacy, Offline mode, and troubleshooting</strong></summary>

<br />

**Privacy.** Inference, prompts, chats, settings, and workspace files stay local with zero telemetry, analytics, or cloud sync. Outbound traffic occurs only when you use web tools, Tailscale Serve, encrypted lock screen push notifications (contain session name and status/reply start, never commands), Discord, network MCP servers, authorized security checks, update checks, or first-run/dictation/engine downloads. Enable **Offline mode** in Settings and restart to disable external checks, integrations, and page network access while keeping local inference and workspace tools working.

**Troubleshooting:**

- **`llama-server` exits immediately on NVIDIA:** copy the matching `cudart-llama-bin-win-cuda-*.zip` DLLs beside `llama-server.exe` matching your `nvidia-smi` CUDA version.
- **Missing tensor error on load:** update `llama.cpp` in Settings or pick a compatible GGUF build.
- **Speculative decoding fails at load:** set speculative mode to `off` or `ngram-mod` (`draft-mtp` requires MTP weights and binary support).
- **Port 8787 already in use:** close the running Accuretta instance or set `ACCURETTA_PORT` before starting a second copy.
- **Missing tool:** run the read-only capability report in Accuretta to see which package, OS feature, or permission it requires.

</details>

<details>
<summary><strong>Repository layout and running the tests</strong></summary>

<br />

```text
accuretta/
  accuretta/              backend modules (agent, core, redteam, runtime, security, server, tools)
  web/                    static frontend (js/, ui/ sections, css/ themes)
  builtin_skills/         built-in playbooks and skills
  tools/
    installer/            Windows Inno Setup installer builder
    maya-package/         Project Maya Windows package builder
    llama-fix/            patched llama.dll build job
  assets/                 bundled local fonts, icons, brand marks, audio, and README media
  bridge.py               main entry point and HTTP/SSE server
  accuretta_app.py        desktop window launcher (pywebview)
  index.html              main web UI shell
  accuretta-notch.html    notch island interface
  start.bat               Windows desktop launcher
  requirements.txt        optional Python packages
  data/                   runtime state, created on first run (gitignored)
```

Run the test suite locally (runs in a throwaway scratch folder and never touches your chats or settings):

```bash
pip install pytest
python tests/check.py
```

`tests/check.py` verifies JavaScript and CSS syntax (when Node.js is installed) and runs the full Python test suite (2,214 tests as of v2.1.1).

</details>

## Status

Built and maintained by one person. Pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

Accuretta is free software under the [GNU AGPL-3.0](LICENSE) (version 3 only). You can use it, change it, and share it, including at work. If you share a modified version, or let others use one over a network, you must share its source code under the same license.

If you want to build it into a closed product, or run a modified version as a service without sharing your changes, see [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md).

Contributions are accepted under the [Contributor License Agreement](CLA.md); see [CONTRIBUTING.md](CONTRIBUTING.md). Bundled third-party components keep their own licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Versions up to and including 1.0.9 were released under the PolyForm Noncommercial License 1.0.0 and keep that license.
