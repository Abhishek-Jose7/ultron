/** Shared protocol contracts, constant-time auth, and structured JSON logging for ULTRON Edge Hub. */

export interface DeviceInfo {
  device_id: string;
  name: string;
  platform: string;
  location: string;
  capabilities: string[];
  kind: "node" | "ui";
  last_seen?: string;
  stats?: Record<string, unknown>;
}

export interface ToolCallRecord {
  tool: string;
  args: Record<string, unknown>;
  ok?: boolean;
}

export interface PendingConfirmation {
  id: string;
  tool: string;
  arguments: Record<string, unknown>;
  summary: string;
  device_id: string;
  session_id: string;
  created_at: number;
}

export interface OpenAIToolSchema {
  type: "function";
  function: {
    name: string;
    description: string;
    parameters: Record<string, unknown>;
  };
}

export interface ChatResponse {
  text: string;
  engine: string;
  tool_calls: ToolCallRecord[];
  pending_confirmation?: PendingConfirmation;
}

export interface StreamEventChunk {
  kind: "clause" | "done";
  text: string;
  engine: string;
  tool_calls?: ToolCallRecord[];
  pending_confirmation?: PendingConfirmation;
}

export function logJson(
  level: "info" | "warn" | "error",
  message: string,
  extra: Record<string, unknown> = {}
): void {
  const line = JSON.stringify({
    ts: new Date().toISOString(),
    level,
    message,
    ...extra,
  });
  if (level === "error") {
    console.error(line);
  } else {
    console.log(line);
  }
}

/** Constant-time token verification using SHA-256 digests so lengths never leak timing. */
export async function verifySecretToken(provided: string, expected: string): Promise<boolean> {
  if (!expected || !provided) return false;
  const enc = new TextEncoder();
  const [digestA, digestB] = await Promise.all([
    crypto.subtle.digest("SHA-256", enc.encode(provided)),
    crypto.subtle.digest("SHA-256", enc.encode(expected)),
  ]);
  return crypto.subtle.timingSafeEqual(digestA, digestB);
}

/** Strip URLs, markdown symbols, dividers, and list ordinals before TTS synthesis. */
export function sanitizeForSpeech(text: string): string {
  let out = String(text || "");
  if (!out.trim()) return "";
  out = out.replace(/\[([^\]]+)\]\(https?:\/\/[^\)]+\)/g, "$1");
  out = out.replace(/https?:\/\/\S+/g, (u) => {
    try {
      const host = new URL(u).hostname.replace(/^www\./, "");
      return host || "the link";
    } catch {
      return "the link";
    }
  });
  out = out.replace(/(?:^|\n|(?<=[.!?]\s))\s*\d{1,2}[.)]\s+(?=[A-Za-z])/g, " ");
  out = out.replace(/[-=~_*`#>|•]{2,}/g, " ");
  out = out.replace(/(?:^|\s)[-*•#>~|]+(?:\s|$)/g, " ");
  out = out.replace(/[*_`#>~|]+/g, " ");
  return out.replace(/\s+/g, " ").trim();
}

/** Split streaming reply text into natural sentence chunks without chopping numbered lists or clauses. */
export function popSpeakableClauses(buffer: string): { clauses: string[]; remainder: string } {
  const clauses: string[] = [];
  let rem = buffer;
  const re = /[.!?](?:\s|$)/g;
  while (rem) {
    re.lastIndex = 0;
    let splitAt = -1;
    let matchLen = 0;
    let m: RegExpExecArray | null;
    while ((m = re.exec(rem)) !== null) {
      const before = rem.slice(0, m.index);
      // Do not split after short list ordinals like "1." or "2." or initials like "J."
      if (/(?:^|\s)\d{1,2}$/.test(before) && m[0].startsWith(".")) {
        continue;
      }
      splitAt = m.index + m[0].length;
      matchLen = m[0].length;
      break;
    }
    if (splitAt < 0 || matchLen === 0) break;
    const chunk = rem.slice(0, splitAt).trim();
    if (chunk) clauses.push(chunk);
    rem = rem.slice(splitAt);
  }
  return { clauses, remainder: rem };
}

export function stripReasoningTags(text: string): string {
  return (text || "")
    .replace(/<think>[\s\S]*?<\/think>/gi, "")
    .replace(/<\/?think>/gi, "")
    .trim();
}
