/** Zero-card STT (Groq Whisper + silence/phantom guard) & multi-provider free LLM router. */

import { logJson, OpenAIToolSchema, sanitizeForSpeech, stripReasoningTags } from "./types";

const WHISPER_PHANTOMS = new Set([
  "thank you",
  "thank you very much",
  "thanks",
  "thanks for watching",
  "thank you for watching",
  "youre welcome",
  "you are welcome",
  "bye",
  "bye bye",
  "goodbye",
  "you",
  "subtitles by",
  "amara org",
]);

export function pcm16ToWav(pcm: Uint8Array, sampleRate = 16000, channels = 1): Uint8Array {
  const wav = new Uint8Array(44 + pcm.byteLength);
  const view = new DataView(wav.buffer);
  const writeStr = (offset: number, s: string) => {
    for (let i = 0; i < s.length; i++) wav[offset + i] = s.charCodeAt(i);
  };
  writeStr(0, "RIFF");
  view.setUint32(4, 36 + pcm.byteLength, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, channels, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * channels * 2, true);
  view.setUint16(32, channels * 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, pcm.byteLength, true);
  wav.set(pcm, 44);
  return wav;
}

export function decodeBase64Bytes(b64: string): Uint8Array {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function encodeBase64Bytes(bytes: Uint8Array): string {
  let bin = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    bin += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(bin);
}

async function extractAudioBase64(out: unknown): Promise<{ audio_b64: string; audio_mime: string }> {
  let bytes: Uint8Array | null = null;
  if (out instanceof Response) {
    bytes = new Uint8Array(await out.arrayBuffer());
  } else if (typeof ReadableStream !== "undefined" && out instanceof ReadableStream) {
    bytes = new Uint8Array(await new Response(out).arrayBuffer());
  } else if (out instanceof ArrayBuffer) {
    bytes = new Uint8Array(out);
  } else if (ArrayBuffer.isView(out)) {
    bytes = new Uint8Array(out.buffer, out.byteOffset, out.byteLength);
  } else if (out && typeof out === "object" && "audio" in out && typeof (out as { audio?: unknown }).audio === "string") {
    const raw = (out as { audio: string }).audio.trim();
    if (!raw) return { audio_b64: "", audio_mime: "" };
    return { audio_b64: raw, audio_mime: raw.startsWith("UklGR") ? "audio/wav" : "audio/mp3" };
  } else if (typeof out === "string") {
    const s = out.trim();
    if (!s) return { audio_b64: "", audio_mime: "" };
    if (s.startsWith("SUQz") || s.startsWith("UklGR") || s.startsWith("//") || /^[A-Za-z0-9+/=\r\n]{40,}$/.test(s)) {
      const clean = s.replace(/\s+/g, "");
      return { audio_b64: clean, audio_mime: clean.startsWith("UklGR") ? "audio/wav" : "audio/mp3" };
    }
    const rawBytes = new Uint8Array(out.length);
    for (let i = 0; i < out.length; i++) rawBytes[i] = out.charCodeAt(i) & 0xff;
    bytes = rawBytes;
  }

  if (!bytes || bytes.byteLength < 64) {
    return { audio_b64: "", audio_mime: "" };
  }
  const isWav =
    bytes.byteLength >= 4 &&
    bytes[0] === 0x52 &&
    bytes[1] === 0x49 &&
    bytes[2] === 0x46 &&
    bytes[3] === 0x46;
  return {
    audio_b64: encodeBase64Bytes(bytes),
    audio_mime: isWav ? "audio/wav" : "audio/mp3",
  };
}

/** Synthesize natural male speech audio on Cloudflare Workers AI for Web/Mobile PWA clients. */
export async function synthesizeEdgeSpeech(
  text: string,
  env: Env
): Promise<{ audio_b64: string; audio_mime: string }> {
  const spoken = sanitizeForSpeech(text).slice(0, 1800);
  if (!spoken || !env.AI) return { audio_b64: "", audio_mime: "" };

  const speaker = (env.CF_TTS_SPEAKER || "zeus").trim() || "zeus";
  for (const model of ["@cf/deepgram/aura-2-en", "@cf/deepgram/aura-1"] as const) {
    try {
      const out =
        model === "@cf/deepgram/aura-2-en"
          ? await env.AI.run("@cf/deepgram/aura-2-en", {
              text: spoken,
              speaker: speaker as "zeus",
              encoding: "mp3",
            })
          : await env.AI.run("@cf/deepgram/aura-1", {
              text: spoken,
              speaker: (speaker === "zeus" ? "orpheus" : speaker) as "orpheus",
              encoding: "mp3",
            });
      const parsed = await extractAudioBase64(out);
      if (parsed.audio_b64) return parsed;
    } catch (err) {
      logJson("warn", "Edge TTS synthesis failed", {
        model,
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }
  return { audio_b64: "", audio_mime: "" };
}

export function wavStats(wav: Uint8Array): { rms: number; peak: number; durationSec: number } {
  if (wav.byteLength <= 44 || String.fromCharCode(wav[0], wav[1], wav[2], wav[3]) !== "RIFF") {
    return { rms: 999, peak: 9999, durationSec: 2.0 };
  }
  const view = new DataView(wav.buffer, wav.byteOffset, wav.byteLength);
  const rate = Math.max(1, view.getUint32(24, true));
  const dataLen = wav.byteLength - 44;
  const count = Math.floor(dataLen / 2);
  if (count <= 0) return { rms: 0, peak: 0, durationSec: 0 };
  let sumSq = 0;
  let peak = 0;
  for (let i = 0; i < count; i++) {
    const sample = view.getInt16(44 + i * 2, true);
    const abs = sample < 0 ? -sample : sample;
    if (abs > peak) peak = abs;
    sumSq += sample * sample;
  }
  return { rms: Math.sqrt(sumSq / count), peak, durationSec: count / rate };
}

export function isLikelyPhantomTranscript(
  text: string,
  rms: number,
  peak: number,
  maxSegDur: number,
  wavDur: number,
  avgLogprob: number
): boolean {
  const norm = (text || "")
    .toLowerCase()
    .replace(/[^\w\s]/g, "")
    .trim();
  if (!norm) return true;
  if (WHISPER_PHANTOMS.has(norm)) {
    if (rms < 190 || peak < 950 || avgLogprob < -0.55 || (wavDur > 0 && maxSegDur > Math.max(6, wavDur * 3))) {
      return true;
    }
  }
  return false;
}

const keyCooldownUntil = new Map<string, number>();
let sttKeyCursor = 0;
let llmKeyCursor = 0;

export function resetGroqRotationState(): void {
  keyCooldownUntil.clear();
  sttKeyCursor = 0;
  llmKeyCursor = 0;
}

export function isGroqTargetCoolingDown(slot: string, now = Date.now()): boolean {
  const until = keyCooldownUntil.get(slot);
  if (!until) return false;
  if (now >= until) {
    keyCooldownUntil.delete(slot);
    return false;
  }
  return true;
}

export function markGroqCooldown(slot: string, status: number, now = Date.now()): void {
  const ttlMs = status === 401 || status === 403 || status === 404 ? 300_000 : 60_000;
  keyCooldownUntil.set(slot, now + ttlMs);
}

export function rotateArray<T>(items: T[], startIdx: number): T[] {
  if (items.length <= 1) return [...items];
  const off = ((startIdx % items.length) + items.length) % items.length;
  return [...items.slice(off), ...items.slice(0, off)];
}

export function parseGroqKeys(rawKey: string | undefined): string[] {
  if (!rawKey) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const part of rawKey.split(/[\n,;]+/)) {
    const clean = part.trim();
    if (clean && clean !== "your_groq_api_key_here" && !seen.has(clean)) {
      seen.add(clean);
      out.push(clean);
    }
  }
  return out;
}

export async function transcribeEdgeAudio(
  audioBytes: Uint8Array,
  env: Env,
  opts: { isRawPcm?: boolean; sampleRate?: number; filename?: string } = {}
): Promise<{ text: string; engine: string }> {
  const wav = opts.isRawPcm ? pcm16ToWav(audioBytes, opts.sampleRate || 16000) : audioBytes;
  const { rms, peak, durationSec } = wavStats(wav);
  if (rms < 35 || peak < 250) {
    return { text: "", engine: "silence-gate" };
  }

  const keys = parseGroqKeys(env.GROQ_API_KEY);
  const rotatedKeys = rotateArray(keys, sttKeyCursor);
  if (keys.length > 0) sttKeyCursor = (sttKeyCursor + 1) % keys.length;
  const sttModel = env.GROQ_STT_MODEL || "whisper-large-v3-turbo";

  const activeKeys = rotatedKeys.filter((k) => !isGroqTargetCoolingDown(`stt:${k}:${sttModel}`));
  for (const key of activeKeys.length ? activeKeys : rotatedKeys) {
    try {
      const form = new FormData();
      const blob = new Blob([wav], { type: "audio/wav" });
      form.append("file", blob, opts.isRawPcm ? "stream.wav" : opts.filename || "audio.wav");
      form.append("model", sttModel);
      form.append("response_format", "verbose_json");
      form.append("language", "en");
      form.append(
        "prompt",
        "ULTRON voice commands: open YouTube, play first video, scroll down, switch tab, close YouTube, desktop 2."
      );

      const resp = await fetch("https://api.groq.com/openai/v1/audio/transcriptions", {
        method: "POST",
        headers: { Authorization: `Bearer ${key}` },
        body: form,
      });
      if (resp.status === 429 || resp.status === 401 || resp.status === 403 || resp.status >= 500) {
        markGroqCooldown(`stt:${key}:${sttModel}`, resp.status);
        continue;
      }
      if (!resp.ok) throw new Error(`Groq STT ${resp.status}`);
      const data = (await resp.json()) as {
        text?: string;
        segments?: Array<{ start?: number; end?: number; avg_logprob?: number }>;
      };
      const text = (data.text || "").trim();
      const segs = data.segments || [];
      let maxSeg = 0;
      let minProb = 0;
      for (const s of segs) {
        const d = Number(s.end || 0) - Number(s.start || 0);
        if (d > maxSeg) maxSeg = d;
        if (typeof s.avg_logprob === "number" && s.avg_logprob < minProb) minProb = s.avg_logprob;
      }
      if (isLikelyPhantomTranscript(text, rms, peak, maxSeg, durationSec, minProb)) {
        return { text: "", engine: "silence-gate" };
      }
      return { text, engine: "groq-whisper" };
    } catch (err) {
      logJson("warn", "Groq Whisper attempt failed", {
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }

  // Backup: Workers AI Whisper tiny when Groq unavailable
  if (env.AI) {
    try {
      const res = (await env.AI.run("@cf/openai/whisper-tiny-en" as keyof AiModels, {
        audio: Array.from(wav),
      })) as { text?: string };
      return { text: (res?.text || "").trim(), engine: "cf-whisper" };
    } catch {
      // Ignore if offline/mocked
    }
  }
  return { text: "", engine: "stt-unavailable" };
}

export interface LLMToolCall {
  id: string;
  name: string;
  arguments: string;
}

export interface LLMCompletionResult {
  content: string;
  toolCalls: LLMToolCall[];
  engine: string;
}

interface ProviderTarget {
  label: string;
  url: string;
  apiKey: string;
  model: string;
  cooldownSlot?: string;
}

export function buildProviderChain(env: Env): ProviderTarget[] {
  const chain: ProviderTarget[] = [];
  const groqKeys = parseGroqKeys(env.GROQ_API_KEY);
  const rotatedKeys = rotateArray(groqKeys, llmKeyCursor);
  if (groqKeys.length > 0) llmKeyCursor = (llmKeyCursor + 1) % groqKeys.length;
  const groqModels = Array.from(
    new Set([env.GROQ_MODEL || "openai/gpt-oss-20b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"])
  );

  // Rotate across all Groq keys on the primary model first, skipping targets in cooldown
  const groqPairs: ProviderTarget[] = [];
  for (const model of groqModels) {
    for (const key of rotatedKeys) {
      groqPairs.push({
        label: `groq:${model}`,
        url: "https://api.groq.com/openai/v1/chat/completions",
        apiKey: key,
        model,
        cooldownSlot: `llm:${key}:${model}`,
      });
    }
  }
  const warmPairs = groqPairs.filter((t) => !t.cooldownSlot || !isGroqTargetCoolingDown(t.cooldownSlot));
  chain.push(...(warmPairs.length ? warmPairs : groqPairs));
  if (env.GEMINI_API_KEY?.trim()) {
    const model = env.GEMINI_MODEL || "gemini-2.5-flash";
    chain.push({
      label: `gemini:${model}`,
      url: "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
      apiKey: env.GEMINI_API_KEY.trim(),
      model,
    });
  }
  if (env.OPENROUTER_API_KEY?.trim()) {
    const model = env.OPENROUTER_MODEL || "meta-llama/llama-3.3-70b-instruct:free";
    chain.push({
      label: `openrouter:${model}`,
      url: "https://openrouter.ai/api/v1/chat/completions",
      apiKey: env.OPENROUTER_API_KEY.trim(),
      model,
    });
  }
  if (env.FALLBACK_LLM_BASE_URL?.trim() && env.FALLBACK_LLM_API_KEY?.trim()) {
    const model = env.FALLBACK_LLM_MODEL || "gpt-4o-mini";
    chain.push({
      label: `custom-cloud:${model}`,
      url: `${env.FALLBACK_LLM_BASE_URL.trim().replace(/\/+$/, "")}/chat/completions`,
      apiKey: env.FALLBACK_LLM_API_KEY.trim(),
      model,
    });
  }
  return chain;
}

export async function runFreeCloudLLM(
  env: Env,
  messages: Array<Record<string, unknown>>,
  tools: OpenAIToolSchema[]
): Promise<LLMCompletionResult> {
  const targets = buildProviderChain(env);
  for (const target of targets) {
    try {
      const resp = await fetch(target.url, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${target.apiKey}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          model: target.model,
          messages,
          tools: tools.length ? tools : undefined,
          tool_choice: tools.length ? "auto" : undefined,
          temperature: 0.3,
          max_tokens: 900,
        }),
      });
      if (resp.status === 401 || resp.status === 403 || resp.status === 404 || resp.status === 429 || resp.status >= 500) {
        if (target.cooldownSlot) markGroqCooldown(target.cooldownSlot, resp.status);
        logJson("warn", "Provider rotated on error status", { provider: target.label, status: resp.status });
        continue;
      }
      if (!resp.ok) {
        logJson("warn", "Provider rejected request", { provider: target.label, status: resp.status });
        continue;
      }
      const data = (await resp.json()) as {
        choices?: Array<{
          message?: {
            content?: string;
            tool_calls?: Array<{ id?: string; function?: { name?: string; arguments?: string } }>;
          };
        }>;
      };
      const msg = data.choices?.[0]?.message;
      const tcs: LLMToolCall[] = (msg?.tool_calls || []).map((tc, idx) => ({
        id: tc.id || `call_${idx}`,
        name: tc.function?.name || "",
        arguments: tc.function?.arguments || "{}",
      }));
      return {
        content: stripReasoningTags(msg?.content || ""),
        toolCalls: tcs.filter((t) => t.name),
        engine: target.label,
      };
    } catch (err) {
      logJson("warn", "Provider fetch error", {
        provider: target.label,
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }

  // Final zero-card cloud backup: Cloudflare Workers AI (10,000 Neurons/day free)
  const cfModel = env.CF_AI_MODEL || "@cf/meta/llama-3.1-8b-instruct";
  if (env.AI) {
    for (const includeTools of [true, false]) {
      try {
        const payload: Record<string, unknown> = {
          messages: messages.map((m) => ({
            role: String(m.role || "user"),
            content: String(m.content || ""),
          })),
          max_tokens: 700,
        };
        if (includeTools && tools.length) payload.tools = tools;
        const out = (await env.AI.run(cfModel as keyof AiModels, payload)) as {
          response?: string;
          tool_calls?: Array<{ name?: string; arguments?: Record<string, unknown> }>;
        };
        const tcs: LLMToolCall[] = (out?.tool_calls || [])
          .filter((tc) => tc.name)
          .map((tc, idx) => ({
            id: `cf_${idx}`,
            name: String(tc.name),
            arguments: JSON.stringify(tc.arguments || {}),
          }));
        return {
          content: stripReasoningTags(out?.response || ""),
          toolCalls: tcs,
          engine: `cf-ai:${cfModel}`,
        };
      } catch (err) {
        if (!includeTools) {
          logJson("error", "Workers AI fallback failed", {
            error: err instanceof Error ? err.message : String(err),
          });
        }
      }
    }
  }

  return {
    content: "All configured cloud AI providers are currently unavailable. Local fast-path controls still work.",
    toolCalls: [],
    engine: "edge-degraded",
  };
}
