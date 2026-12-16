# JARVIS v3 — Multi-Device Hybrid AI Assistant

A modular, multi-device personal assistant built with a central **FastAPI Hub** and thin **OS/Voice Satellite Nodes**, featuring:

- **Groq Primary + Offline Hybrid Fallback**:
  - **Tier 0 (Offline, <50ms):** Word-boundary deterministic fast-path (`time`, `date`, `mute`/`unmute`, `volume`, `lock`, `screenshot`, `open <app/site>`, `cancel shutdown`, learned macros).
  - **Tier 1 (Online Primary):** Groq tool-calling LLM (`llama-3.3-70b-versatile`) + Groq Whisper STT (`whisper-large-v3-turbo`).
  - **Tier 2 (Offline Fallback):** Automatic fallback to local **Ollama** (`gemma3:4b` or any local model), offline **Vosk** (`models/vosk-small-en-in`), offline **Piper / dedicated SAPI5 TTS**, and cached **Open-Meteo** weather.
- **Multi-Device Out of the Box**:
  - **Windows / Linux / macOS Nodes (`jarvis-node`):** Local wake-word (`openWakeWord` or constrained Vosk grammar) + dynamic VAD + remote OS RPC (`pycaw` volume, system stats, allowlisted apps, clipboard, screenshots, lock/power).
  - **Mobile & Desktop Web PWA:** Served directly by the Hub (`http://<host>:8765/?token=...`) with live chat, 16 kHz WAV mic recording, device control cards, calendar/reminders, and memory/skills browser.
  - **Telegram & WhatsApp Channels:** Optional Telegram bot (text, voice notes, inline confirmation buttons, reminder pushes) and WhatsApp Cloud API / local Baileys bridge webhooks.
- **Hermes Ecosystem Integration**:
  - Workspace-jailed coding-agent tools (`code_read_file`, `code_write_file`, `code_edit_file`, `code_search`, `code_inspect_repo`, `code_run_shell`, `delegate_coding_task`).
  - Hermes-compatible `skills/<name>/SKILL.md` procedural skills.
  - Bidirectional **MCP** support: `jarvis-mcp` exposes JARVIS Hub to Hermes Agent / IDEs, and `mcp_servers.json` lets JARVIS mount external MCP servers (such as `cua-driver`).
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
uv run jarvis

# Single-PC without microphone capture:
uv run jarvis --no-voice

# Standalone Hub (e.g. always-on host / server):
uv run jarvis-hub

# Satellite device connecting to a Hub (over LAN or Tailscale):
uv run jarvis-node --hub ws://192.168.1.10:8765/ws

# Interactive terminal chat client:
uv run jarvis-cli

# MCP stdio server (for Hermes Agent, Claude Desktop, or IDEs):
uv run jarvis-mcp
```

## Testing

```powershell
uv run pytest
```
