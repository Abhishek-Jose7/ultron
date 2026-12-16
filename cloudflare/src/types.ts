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

/** Split streaming reply text into speakable sentence/clause chunks. */
export function popSpeakableClauses(buffer: string): { clauses: string[]; remainder: string } {
  const clauses: string[] = [];
  let rem = buffer;
  const re = /(.+?[.!?](?:\s|$)|.{42,}?[;,:](?:\s|$))/s;
  while (rem) {
    const m = re.exec(rem);
    if (!m) break;
    const chunk = m[1].trim();
    if (chunk) clauses.push(chunk);
    rem = rem.slice(m.index + m[0].length);
  }
  return { clauses, remainder: rem };
}

export function stripReasoningTags(text: string): string {
  return (text || "")
    .replace(/<think>[\s\S]*?<\/think>/gi, "")
    .replace(/<\/?think>/gi, "")
    .trim();
}
