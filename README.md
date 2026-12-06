# gemini-gpt-collab

An Antigravity Skill and standalone zero-dependency Python CLI for **dual-agent shared-workspace collaboration** between **Gemini (Antigravity, Designer/Acceptor)** and **ChatGPT/Codex (Executor)**, with optional third-party **Manager** oversight.

## Features

- **File-mailbox + Atomic State Machine (`STATE.json` / `HISTORY.jsonl`)**: Prevents race conditions via `mkstemp` + `fsync` + `os.replace`, enforces strict turn ownership, and records SHA-256 hashes for active orders, reports, reviews, and directives.
- **One-Command Workspace Bootstrap (`bootstrap`)**: Scaffolds `collab/`, copies `bus.py` into the target repo, generates `PROTOCOL.md` (and optional `MANAGER.md`), issues a zero-cost `handshake-001` order, and outputs a ready-to-paste GPT handshake prompt.
- **Scheme 1 + Scheme 2 Wakeups (`wait`)**: Supports both manual short-phrase relays and continuous automatic file-polling wakeups (with graceful early wakeup when the designer closes a campaign with `status: "completed"`).
- **Built-in Secret-Leak Guard (`scan` & pre-handover checks)**: Blocks API keys, Bearer tokens, GitHub PATs, and private keys from entering `collab/`.
- **Optional Third-Party Manager (`directive`)**: Supports `advisory`, `required`, and `hold` course-correction directives without stealing turn ownership.

## Install as an Antigravity Skill

### Option A: Global Skill (available in all workspaces)

```powershell
git clone https://github.com/muqovo/gemini-gpt-collab.git "$HOME\.gemini\config\skills\gemini-gpt-collab"
```

Or run the bundled installer after cloning anywhere:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_global.ps1
```

### Option B: Workspace Skill (single project)

```powershell
git clone https://github.com/muqovo/gemini-gpt-collab.git ".agents\skills\gemini-gpt-collab"
```

## Quick Start (Standalone CLI)

```powershell
# 1. Bootstrap a workspace and print the copy-paste GPT handshake prompt
python -X utf8 scripts/collab_bus.py --root "D:\path\to\project" bootstrap --goal "Your task goal" --print-prompt

# 2. Check status & SHA-256 integrity
python -X utf8 "D:\path\to\project\collab\bus.py" status

# 3. Scan for accidental secret leaks
python -X utf8 "D:\path\to\project\collab\bus.py" scan

# 4. Wait for the other agent to hand over (Scheme 2 auto-relay)
python -X utf8 "D:\path\to\project\collab\bus.py" wait --for designer --after-seq 1 --timeout 2700 --interval 2.0
```

## Repository Layout

```text
.
├── SKILL.md                        # Antigravity Skill definition
├── README.md                       # Overview & installation guide
├── scripts/
│   ├── collab_bus.py               # Standalone zero-dependency Python bus CLI
│   └── install_global.ps1          # One-click Windows global skill installer
└── references/
    ├── prompts.md                  # Ready-to-use handshake & relay prompt templates
    └── workflow_patterns.md        # Battle-tested multi-round operating guide
```
