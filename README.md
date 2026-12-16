# ULTRON v3 — Multi-Device Hybrid AI Assistant

A modular, multi-device personal assistant built with a central **FastAPI Hub** and thin **OS/Voice Satellite Nodes**, featuring:

- **Groq Primary + Offline Hybrid Fallback**:
  - **Tier 0 (Offline, <50ms):** Word-boundary deterministic fast-path (`time`, `date`, `mute`/`unmute`, `volume`, `lock`, `screenshot`, `open <app/site>`, `cancel shutdown`, learned macros).
  - **Tier 1 (Online Primary):** Groq tool-calling LLM (`llama-3.3-70b-versatile`) + Groq Whisper STT (`whisper-large-v3-turbo`).
  - **Tier 2 (Offline Fallback):** Automatic fallback to local **Ollama** (`gemma3:4b` or any local model), offline **Vosk** (`models/vosk-small-en-in`), offline **Piper / dedicated SAPI5 TTS**, and cached **Open-Meteo** weather.
- **Multi-Device Out of the Box**:
  - **Windows / Linux / macOS Nodes (`ultron-node`):** Local wake-word (`openWakeWord` or constrained Vosk grammar) + dynamic VAD + remote OS RPC (`pycaw` volume, system stats, allowlisted apps, clipboard, screenshots, lock/power).
  - **Mobile & Desktop Web PWA:** Served directly by the Hub (`http://<host>:8765/?token=...`) with live chat, 16 kHz WAV mic recording, device control cards, calendar/reminders, and memory/skills browser.
  - **Telegram & WhatsApp Channels:** Optional Telegram bot (text, voice notes, inline confirmation buttons, reminder pushes) and WhatsApp Cloud API / local Baileys bridge webhooks.
- **Hermes Ecosystem Integration**:
  - Workspace-jailed coding-agent tools (`code_read_file`, `code_write_file`, `code_edit_file`, `code_search`, `code_inspect_repo`, `code_run_shell`, `delegate_coding_task`).
  - Hermes-compatible `skills/<name>/SKILL.md` procedural skills.
  - Bidirectional **MCP** support: `ultron-mcp` exposes ULTRON Hub to Hermes Agent / IDEs, and `mcp_servers.json` lets ULTRON mount external MCP servers (such as `cua-driver`).
  - `/api/hermes/inbound` webhook bridge.

## Setup

```powershell
# 1. Install dependencies into .venv (Python 3.12 via uv)
uv sync --extra dev

# 2. Configure .env (copy from .env.example and set GROQ_API_KEY, etc.)
```

## Running

```powershell
# Single-PC mode (Hub + Web PWA + Windows Voice/OS Node):
uv run ultron

# Single-PC without microphone capture:
uv run ultron --no-voice

# Standalone Hub (e.g. always-on host / server):
uv run ultron-hub

# Satellite device connecting to a Hub (over LAN or Tailscale):
uv run ultron-node --hub ws://192.168.1.10:8765/ws

# Interactive terminal chat client:
uv run ultron-cli

# MCP stdio server (for Hermes Agent, Claude Desktop, or IDEs):
uv run ultron-mcp
```

## Testing

```powershell
uv run pytest
```

## Deploying Your Own 24/7 Cloudflare Edge Hub (Zero Credit Card)

Another user can stand up their own private instance on a free Cloudflare account (`Workers + Durable Objects + D1 + Vectorize + Workers AI`):

```powershell
cd cloudflare
npm install
npx wrangler login
npx wrangler d1 create ultron-db --no-update-config
npx wrangler vectorize create ultron-brain --dimensions=384 --metric=cosine --no-update-config
# Paste the returned D1 database_id into cloudflare/wrangler.jsonc
npx wrangler d1 migrations apply ultron-db --remote
npx wrangler secret put ULTRON_AUTH_TOKEN
npx wrangler secret put GROQ_API_KEY
npm run deploy
```

Then set `ULTRON_HUB_URL=https://ultron-edge-hub.<subdomain>.workers.dev` and `ULTRON_AUTH_TOKEN` in `.env`, and run `uv run ultron-shortcuts --startup` on Windows (or `uv run ultron` / `uv run ultron-node`).
