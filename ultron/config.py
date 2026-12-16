"""Centralized configuration for ULTRON Hub, Nodes, Channels, and MCP."""

from __future__ import annotations

import os
import re
import secrets
import socket
from pathlib import Path
from typing import List, Tuple

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_project_root() / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # Paths
    base_dir: Path = Field(default_factory=_project_root)

    # Hub & Security
    ultron_host: str = Field(default="0.0.0.0", validation_alias=AliasChoices("ULTRON_HOST", "JARVIS_HOST"))
    ultron_port: int = Field(default=8765, validation_alias=AliasChoices("ULTRON_PORT", "JARVIS_PORT"))
    ultron_auth_token: str = Field(default="", validation_alias=AliasChoices("ULTRON_AUTH_TOKEN", "JARVIS_AUTH_TOKEN"))
    ultron_hub_url: str = Field(default="", validation_alias=AliasChoices("ULTRON_HUB_URL", "JARVIS_HUB_URL"))

    # Node identity
    device_id: str = Field(default="", alias="DEVICE_ID")
    device_name: str = Field(default="", alias="DEVICE_NAME")
    device_location: str = Field(default="desk", alias="DEVICE_LOCATION")
    wake_word: str = Field(default="ultron", alias="WAKE_WORD")

    # Primary Cloud (Groq) — supports comma-separated GROQ_API_KEY values for automatic key rotation
    groq_api_key: str = Field(default="", alias="GROQ_API_KEY")
    groq_model: str = Field(default="openai/gpt-oss-20b", alias="GROQ_MODEL")
    groq_stt_model: str = Field(default="whisper-large-v3-turbo", alias="GROQ_STT_MODEL")

    # Optional Free-Tier Cloud Backups (used automatically if Groq hits 429 rate limits)
    cerebras_api_key: str = Field(default="", alias="CEREBRAS_API_KEY")
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    fallback_llm_base_url: str = Field(default="", alias="FALLBACK_LLM_BASE_URL")
    fallback_llm_api_key: str = Field(default="", alias="FALLBACK_LLM_API_KEY")
    fallback_llm_model: str = Field(default="", alias="FALLBACK_LLM_MODEL")

    # Audio & Widget UI
    audio_input_device: str = Field(default="", alias="AUDIO_INPUT_DEVICE")
    show_widget: bool = Field(default=True, alias="SHOW_WIDGET")

    # Interactive Browser & Desktop Control
    managed_browser: bool = Field(default=True, alias="MANAGED_BROWSER")
    browser_channel: str = Field(default="chrome", alias="BROWSER_CHANNEL")
    chrome_cdp_url: str = Field(default="http://127.0.0.1:9222", alias="CHROME_CDP_URL")

    # Offline Fallback
    offline_mode: bool = Field(default=False, alias="OFFLINE_MODE")
    ollama_base_url: str = Field(default="http://localhost:11434", alias="OLLAMA_BASE_URL")
    ollama_model: str = Field(default="gemma3:4b", alias="OLLAMA_MODEL")
    vosk_model_path: str = Field(default="models/vosk-small-en-in", alias="VOSK_MODEL_PATH")
    tts_engine: str = Field(default="auto", alias="TTS_ENGINE")
    edge_tts_voice: str = Field(default="en-US-AndrewNeural", alias="EDGE_TTS_VOICE")
    piper_voice: str = Field(default="en_GB-alan-medium", alias="PIPER_VOICE")
    voice_rate: int = Field(default=150, alias="VOICE_RATE")
    voice_volume: float = Field(default=1.0, alias="VOICE_VOLUME")

    # Cognitive Memory & Embeddings
    embedding_model: str = Field(default="BAAI/bge-small-en-v1.5", alias="EMBEDDING_MODEL")
    enable_onnx_embedder: bool = Field(default=True, alias="ENABLE_ONNX_EMBEDDER")
    sleep_consolidation_interval_sec: int = Field(default=1800, alias="SLEEP_CONSOLIDATION_INTERVAL_SEC")

    # Coding Agent & Hermes Ecosystem
    coding_workspace: str = Field(default_factory=lambda: str(_project_root()), alias="CODING_WORKSPACE")
    enable_coding_tools: bool = Field(default=True, alias="ENABLE_CODING_TOOLS")
    mcp_servers_file: str = Field(default="mcp_servers.json", alias="MCP_SERVERS_FILE")

    # Telegram Channel
    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")
    telegram_allowed_user_ids: str = Field(default="", alias="TELEGRAM_ALLOWED_USER_IDS")

    # WhatsApp Channel (Meta Cloud API or Local Bridge)
    whatsapp_mode: str = Field(default="cloud", alias="WHATSAPP_MODE")
    whatsapp_verify_token: str = Field(default="ultron-whatsapp-verify", alias="WHATSAPP_VERIFY_TOKEN")
    whatsapp_access_token: str = Field(default="", alias="WHATSAPP_ACCESS_TOKEN")
    whatsapp_phone_number_id: str = Field(default="", alias="WHATSAPP_PHONE_NUMBER_ID")
    whatsapp_bridge_url: str = Field(default="", alias="WHATSAPP_BRIDGE_URL")
    whatsapp_allowed_numbers: str = Field(default="", alias="WHATSAPP_ALLOWED_NUMBERS")

    # Email (Optional)
    smtp_server: str = Field(default="", alias="SMTP_SERVER")
    smtp_port: int = Field(default=587, alias="SMTP_PORT")
    imap_server: str = Field(default="", alias="IMAP_SERVER")
    imap_port: int = Field(default=993, alias="IMAP_PORT")
    email_address: str = Field(default="", alias="EMAIL_ADDRESS")
    email_password: str = Field(default="", alias="EMAIL_PASSWORD")

    # Weather / Logging
    weather_api_key: str = Field(default="", alias="WEATHER_API_KEY")
    weather_default_city: str = Field(default="", alias="WEATHER_DEFAULT_CITY")
    debug: bool = Field(default=False, alias="DEBUG")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    @property
    def data_dir(self) -> Path:
        return self.base_dir / "data"

    @property
    def logs_dir(self) -> Path:
        return self.base_dir / "logs"

    @property
    def models_dir(self) -> Path:
        return self.base_dir / "models"

    @property
    def skills_dir(self) -> Path:
        return self.base_dir / "skills"

    @property
    def audio_cache_dir(self) -> Path:
        return self.data_dir / "audio_cache"

    @property
    def browser_profile_dir(self) -> Path:
        return self.data_dir / "chrome_profile"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ultron.db"

    @property
    def resolved_vosk_path(self) -> Path:
        p = Path(self.vosk_model_path)
        return p if p.is_absolute() else (self.base_dir / p)

    @property
    def resolved_coding_workspace(self) -> Path:
        p = Path(self.coding_workspace)
        return (p if p.is_absolute() else (self.base_dir / p)).resolve()

    @property
    def resolved_mcp_file(self) -> Path:
        p = Path(self.mcp_servers_file)
        return p if p.is_absolute() else (self.base_dir / p)

    @property
    def resolved_device_id(self) -> str:
        if self.device_id.strip():
            return self.device_id.strip()
        host = socket.gethostname().lower().replace(" ", "-")
        return f"{host}-{os.name}"

    @property
    def resolved_device_name(self) -> str:
        if self.device_name.strip():
            return self.device_name.strip()
        return socket.gethostname()

    @property
    def groq_key_list(self) -> List[str]:
        keys: List[str] = []
        for k in re.split(r"[\n,;]+", self.groq_api_key):
            cleaned = k.strip()
            if cleaned and cleaned != "your_groq_api_key_here" and cleaned not in keys:
                keys.append(cleaned)
        return keys

    @property
    def primary_groq_key(self) -> str:
        keys = self.groq_key_list
        return keys[0] if keys else ""

    @property
    def resolved_hub_http_url(self) -> str:
        raw = self.ultron_hub_url.strip().rstrip("/")
        if raw:
            if raw.startswith("wss://"):
                return "https://" + raw.removeprefix("wss://").removesuffix("/ws")
            if raw.startswith("ws://"):
                return "http://" + raw.removeprefix("ws://").removesuffix("/ws")
            return raw.removesuffix("/ws")
        host = "127.0.0.1" if self.ultron_host in {"0.0.0.0", "::"} else self.ultron_host
        return f"http://{host}:{self.ultron_port}"

    @property
    def resolved_hub_ws_url(self) -> str:
        base = self.resolved_hub_http_url
        if base.startswith("https://"):
            return "wss://" + base.removeprefix("https://") + "/ws"
        if base.startswith("http://"):
            return "ws://" + base.removeprefix("http://") + "/ws"
        return base + "/ws"

    @property
    def has_groq(self) -> bool:
        return bool(self.groq_key_list) and not self.offline_mode

    @property
    def fallback_cloud_providers(self) -> List[Tuple[str, str, str, str]]:
        """Return ordered (name, openai_base_url, api_key, model) tuples for free-tier 429 failover."""
        if self.offline_mode:
            return []
        providers: List[Tuple[str, str, str, str]] = []
        if self.cerebras_api_key.strip():
            providers.append(("cerebras", "https://api.cerebras.ai/v1", self.cerebras_api_key.strip(), "llama-3.3-70b"))
        if self.gemini_api_key.strip():
            providers.append(
                (
                    "gemini",
                    "https://generativelanguage.googleapis.com/v1beta/openai",
                    self.gemini_api_key.strip(),
                    "gemini-2.5-flash",
                )
            )
        if self.openrouter_api_key.strip():
            providers.append(
                (
                    "openrouter",
                    "https://openrouter.ai/api/v1",
                    self.openrouter_api_key.strip(),
                    "meta-llama/llama-3.3-70b-instruct:free",
                )
            )
        if self.fallback_llm_base_url.strip() and self.fallback_llm_api_key.strip():
            providers.append(
                (
                    "custom-cloud",
                    self.fallback_llm_base_url.strip().rstrip("/"),
                    self.fallback_llm_api_key.strip(),
                    self.fallback_llm_model.strip() or "gpt-4o-mini",
                )
            )
        return providers

    @property
    def telegram_allowlist(self) -> List[int]:
        out: List[int] = []
        for part in self.telegram_allowed_user_ids.split(","):
            part = part.strip()
            if part.isdigit():
                out.append(int(part))
        return out

    @property
    def whatsapp_allowlist(self) -> List[str]:
        return [p.strip() for p in self.whatsapp_allowed_numbers.split(",") if p.strip()]

    def ensure_initialized(self) -> "Settings":
        """Create required directories and auto-generate an auth token if missing."""
        for folder in (
            self.data_dir,
            self.logs_dir,
            self.models_dir,
            self.skills_dir,
            self.audio_cache_dir,
        ):
            folder.mkdir(parents=True, exist_ok=True)

        if not self.ultron_auth_token.strip():
            token = secrets.token_urlsafe(24)
            self.ultron_auth_token = token
            self._persist_env_var("ULTRON_AUTH_TOKEN", token)
        return self

    def _persist_env_var(self, key: str, value: str) -> None:
        env_path = self.base_dir / ".env"
        if not env_path.exists():
            env_path.write_text(f"{key}={value}\n", encoding="utf-8")
            return
        lines = env_path.read_text(encoding="utf-8").splitlines()
        updated = False
        new_lines = []
        for line in lines:
            if line.startswith(f"{key}="):
                new_lines.append(f"{key}={value}")
                updated = True
            else:
                new_lines.append(line)
        if not updated:
            new_lines.append(f"{key}={value}")
        env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def get_settings() -> Settings:
    return Settings().ensure_initialized()
