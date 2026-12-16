/** Runtime Wrangler Secrets (set via `npx wrangler secret put <NAME>` or `.dev.vars`; never committed to config). */

interface Env {
  ULTRON_AUTH_TOKEN?: string;
  JARVIS_AUTH_TOKEN?: string;
  GROQ_API_KEY?: string;
  GEMINI_API_KEY?: string;
  OPENROUTER_API_KEY?: string;
  FALLBACK_LLM_BASE_URL?: string;
  FALLBACK_LLM_API_KEY?: string;
  FALLBACK_LLM_MODEL?: string;
  TELEGRAM_BOT_TOKEN?: string;
  TELEGRAM_ALLOWED_USER_IDS?: string;
  TELEGRAM_WEBHOOK_SECRET?: string;
  WHATSAPP_VERIFY_TOKEN?: string;
  WHATSAPP_ACCESS_TOKEN?: string;
  WHATSAPP_PHONE_NUMBER_ID?: string;
}
