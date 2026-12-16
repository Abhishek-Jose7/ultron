/** Persistent D1 + Vectorize Cognitive Brain (episodic decay, semantic beliefs, KG, agenda). */

import { logJson } from "./types";

const SCHEMA_STATEMENTS = [
  `CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, content TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)`,
  `CREATE TABLE IF NOT EXISTS interactions (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL DEFAULT 'default', device_id TEXT NOT NULL DEFAULT 'web', channel TEXT NOT NULL DEFAULT 'ws', user_input TEXT NOT NULL, response TEXT NOT NULL, tool_calls TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL)`,
  `CREATE INDEX IF NOT EXISTS idx_interactions_session ON interactions(session_id, id DESC)`,
  `CREATE TABLE IF NOT EXISTS calendar_events (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, event_date TEXT NOT NULL, event_time TEXT NOT NULL DEFAULT '', description TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)`,
  `CREATE TABLE IF NOT EXISTS reminders (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, due_date TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', target_device_id TEXT NOT NULL DEFAULT '', completed INTEGER NOT NULL DEFAULT 0, notified INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)`,
  `CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(completed, notified, due_date)`,
  `CREATE TABLE IF NOT EXISTS semantic_beliefs (id INTEGER PRIMARY KEY AUTOINCREMENT, subject TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, confidence REAL NOT NULL DEFAULT 0.9, updated_at TEXT NOT NULL, UNIQUE(subject, key))`,
  `CREATE TABLE IF NOT EXISTS episodic_memories (id INTEGER PRIMARY KEY AUTOINCREMENT, summary TEXT NOT NULL, entities TEXT NOT NULL DEFAULT '[]', importance REAL NOT NULL DEFAULT 5.0, access_count INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0, embedding_json TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL, last_accessed_at TEXT NOT NULL)`,
  `CREATE TABLE IF NOT EXISTS kg_edges (id INTEGER PRIMARY KEY AUTOINCREMENT, src_entity TEXT NOT NULL, relation TEXT NOT NULL, dst_entity TEXT NOT NULL, weight REAL NOT NULL DEFAULT 1.0, updated_at TEXT NOT NULL, UNIQUE(src_entity, relation, dst_entity))`,
  `CREATE TABLE IF NOT EXISTS kv_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)`,
];

const EMBED_DIM = 384;

function hashProjectionEmbedding(text: string): number[] {
  const vec = new Float64Array(EMBED_DIM);
  const normText = (text || "").toLowerCase().replace(/\s+/g, " ").trim();
  if (!normText) return Array.from(vec);
  const tokens = normText.split(" ");
  for (const tok of tokens) {
    for (let i = 0; i <= Math.max(0, tok.length - 3); i++) {
      const gram = tok.slice(i, i + 3);
      let h = 2166136261;
      for (let j = 0; j < gram.length; j++) {
        h ^= gram.charCodeAt(j);
        h = Math.imul(h, 16777619);
      }
      const idx = (h >>> 0) % EMBED_DIM;
      vec[idx] += 1;
    }
  }
  let mag = 0;
  for (let i = 0; i < EMBED_DIM; i++) mag += vec[i] * vec[i];
  const inv = mag > 0 ? 1 / Math.sqrt(mag) : 0;
  return Array.from(vec, (v) => Number((v * inv).toFixed(6)));
}

function cosineSim(a: number[], b: number[]): number {
  const n = Math.min(a.length, b.length);
  if (n === 0) return 0;
  let dot = 0;
  let na = 0;
  let nb = 0;
  for (let i = 0; i < n; i++) {
    dot += a[i] * b[i];
    na += a[i] * a[i];
    nb += b[i] * b[i];
  }
  return na > 0 && nb > 0 ? dot / (Math.sqrt(na) * Math.sqrt(nb)) : 0;
}

export class EdgeMemoryStore {
  private schemaReady = false;

  constructor(
    private readonly db: D1Database,
    private readonly vec: VectorizeIndex | undefined,
    private readonly ai: Ai | undefined,
    private readonly embedModel: string = "@cf/baai/bge-small-en-v1.5"
  ) {}

  async ensureSchema(): Promise<void> {
    if (this.schemaReady) return;
    await this.db.batch(SCHEMA_STATEMENTS.map((sql) => this.db.prepare(sql)));
    this.schemaReady = true;
  }

  async embed(text: string): Promise<number[]> {
    const clean = (text || "").trim();
    if (!clean) return new Array<number>(EMBED_DIM).fill(0);
    if (this.ai) {
      try {
        const res = (await this.ai.run(this.embedModel as keyof AiModels, {
          text: [clean],
        })) as { data?: number[][] };
        const arr = res?.data?.[0];
        if (Array.isArray(arr) && arr.length === EMBED_DIM) return arr;
      } catch (err) {
        logJson("warn", "Workers AI embed fallback to local hash", {
          error: err instanceof Error ? err.message : String(err),
        });
      }
    }
    return hashProjectionEmbedding(clean);
  }

  // --- Interactions & Notes ---

  async storeInteraction(
    userInput: string,
    response: string,
    opts: { sessionId?: string; deviceId?: string; channel?: string; toolCalls?: unknown[] } = {}
  ): Promise<void> {
    await this.ensureSchema();
    await this.db
      .prepare(
        `INSERT INTO interactions (session_id, device_id, channel, user_input, response, tool_calls, created_at)
         VALUES (?, ?, ?, ?, ?, ?, ?)`
      )
      .bind(
        opts.sessionId || "default",
        opts.deviceId || "web",
        opts.channel || "ws",
        userInput,
        response,
        JSON.stringify(opts.toolCalls || []),
        new Date().toISOString()
      )
      .run();
  }

  async getRecentInteractions(sessionId?: string, limit = 6): Promise<Array<Record<string, unknown>>> {
    await this.ensureSchema();
    const res = sessionId
      ? await this.db
          .prepare(`SELECT * FROM interactions WHERE session_id = ? ORDER BY id DESC LIMIT ?`)
          .bind(sessionId, limit)
          .all()
      : await this.db.prepare(`SELECT * FROM interactions ORDER BY id DESC LIMIT ?`).bind(limit).all();
    return (res.results || []).reverse();
  }

  async searchInteractions(query = "", limit = 12): Promise<Array<Record<string, unknown>>> {
    await this.ensureSchema();
    const q = query.trim();
    const res = q
      ? await this.db
          .prepare(
            `SELECT * FROM interactions WHERE user_input LIKE ? OR response LIKE ? ORDER BY id DESC LIMIT ?`
          )
          .bind(`%${q}%`, `%${q}%`, limit)
          .all()
      : await this.db.prepare(`SELECT * FROM interactions ORDER BY id DESC LIMIT ?`).bind(limit).all();
    return res.results || [];
  }

  async saveNote(title: string, content: string, tags = ""): Promise<number> {
    await this.ensureSchema();
    const res = await this.db
      .prepare(`INSERT INTO notes (title, content, tags, created_at) VALUES (?, ?, ?, ?)`)
      .bind(title.trim(), content.trim(), tags.trim(), new Date().toISOString())
      .run();
    return Number(res.meta?.last_row_id || 0);
  }

  async searchNotes(query = "", limit = 15): Promise<Array<Record<string, unknown>>> {
    await this.ensureSchema();
    const q = query.trim();
    const res = q
      ? await this.db
          .prepare(`SELECT * FROM notes WHERE title LIKE ? OR content LIKE ? OR tags LIKE ? ORDER BY id DESC LIMIT ?`)
          .bind(`%${q}%`, `%${q}%`, `%${q}%`, limit)
          .all()
      : await this.db.prepare(`SELECT * FROM notes ORDER BY id DESC LIMIT ?`).bind(limit).all();
    return res.results || [];
  }

  // --- Calendar & Reminders ---

  async addCalendarEvent(
    title: string,
    eventDate: string,
    eventTime = "",
    description = ""
  ): Promise<Record<string, unknown>> {
    await this.ensureSchema();
    const now = new Date().toISOString();
    const res = await this.db
      .prepare(
        `INSERT INTO calendar_events (title, event_date, event_time, description, created_at) VALUES (?, ?, ?, ?, ?)`
      )
      .bind(title.trim(), eventDate.trim(), eventTime.trim(), description.trim(), now)
      .run();
    return {
      id: Number(res.meta?.last_row_id || 0),
      title: title.trim(),
      event_date: eventDate.trim(),
      event_time: eventTime.trim(),
      description: description.trim(),
      created_at: now,
    };
  }

  async getCalendarEvents(includePast = false, limit = 30): Promise<Array<Record<string, unknown>>> {
    await this.ensureSchema();
    const today = new Date().toISOString().slice(0, 10);
    const res = includePast
      ? await this.db
          .prepare(`SELECT * FROM calendar_events ORDER BY event_date ASC, event_time ASC LIMIT ?`)
          .bind(limit)
          .all()
      : await this.db
          .prepare(`SELECT * FROM calendar_events WHERE event_date >= ? ORDER BY event_date ASC, event_time ASC LIMIT ?`)
          .bind(today, limit)
          .all();
    return res.results || [];
  }

  async removeCalendarEvent(id: number): Promise<boolean> {
    await this.ensureSchema();
    const res = await this.db.prepare(`DELETE FROM calendar_events WHERE id = ?`).bind(id).run();
    return Number(res.meta?.changes || 0) > 0;
  }

  async addReminder(
    title: string,
    dueDateIso: string,
    description = "",
    targetDeviceId = ""
  ): Promise<number> {
    await this.ensureSchema();
    const res = await this.db
      .prepare(
        `INSERT INTO reminders (title, due_date, description, target_device_id, completed, notified, created_at)
         VALUES (?, ?, ?, ?, 0, 0, ?)`
      )
      .bind(title.trim(), dueDateIso, description.trim(), targetDeviceId.trim(), new Date().toISOString())
      .run();
    return Number(res.meta?.last_row_id || 0);
  }

  async listReminders(includeCompleted = false): Promise<Array<Record<string, unknown>>> {
    await this.ensureSchema();
    const sql = includeCompleted
      ? `SELECT * FROM reminders ORDER BY due_date ASC`
      : `SELECT * FROM reminders WHERE completed = 0 ORDER BY due_date ASC`;
    const res = await this.db.prepare(sql).all();
    return res.results || [];
  }

  async completeReminder(id: number): Promise<boolean> {
    await this.ensureSchema();
    const res = await this.db.prepare(`UPDATE reminders SET completed = 1 WHERE id = ?`).bind(id).run();
    return Number(res.meta?.changes || 0) > 0;
  }

  async getDuePendingReminders(nowIso = new Date().toISOString()): Promise<Array<Record<string, unknown>>> {
    await this.ensureSchema();
    const res = await this.db
      .prepare(`SELECT * FROM reminders WHERE completed = 0 AND notified = 0 AND due_date <= ? ORDER BY due_date ASC`)
      .bind(nowIso)
      .all();
    return res.results || [];
  }

  async markReminderNotified(id: number): Promise<void> {
    await this.ensureSchema();
    await this.db.prepare(`UPDATE reminders SET notified = 1 WHERE id = ?`).bind(id).run();
  }

  async nextAlarmTimestampMs(): Promise<number | null> {
    await this.ensureSchema();
    const row = await this.db
      .prepare(`SELECT due_date FROM reminders WHERE completed = 0 AND notified = 0 ORDER BY due_date ASC LIMIT 1`)
      .first<{ due_date: string }>();
    if (!row?.due_date) return null;
    const ms = Date.parse(row.due_date);
    return Number.isFinite(ms) ? ms : null;
  }

  // --- Cognitive Memory: Beliefs, Vector Episodes, Associative KG ---

  async learnBelief(subject: string, key: string, value: string, confidence = 0.9): Promise<void> {
    await this.ensureSchema();
    await this.db
      .prepare(
        `INSERT INTO semantic_beliefs (subject, key, value, confidence, updated_at)
         VALUES (?, ?, ?, ?, ?)
         ON CONFLICT(subject, key) DO UPDATE SET value = excluded.value, confidence = excluded.confidence, updated_at = excluded.updated_at`
      )
      .bind(subject.trim().toLowerCase(), key.trim().toLowerCase(), value.trim(), confidence, new Date().toISOString())
      .run();
  }

  async listSemanticBeliefs(query = "", limit = 25): Promise<Array<Record<string, unknown>>> {
    await this.ensureSchema();
    const q = query.trim().toLowerCase();
    const res = q
      ? await this.db
          .prepare(
            `SELECT * FROM semantic_beliefs
             WHERE lower(subject) LIKE ? OR lower(key) LIKE ? OR lower(value) LIKE ?
             ORDER BY updated_at DESC LIMIT ?`
          )
          .bind(`%${q}%`, `%${q}%`, `%${q}%`, limit)
          .all()
      : await this.db.prepare(`SELECT * FROM semantic_beliefs ORDER BY updated_at DESC LIMIT ?`).bind(limit).all();
    return res.results || [];
  }

  async recordEpisode(summary: string, importance = 5.0, entities: string[] = []): Promise<number> {
    await this.ensureSchema();
    const clean = summary.trim();
    const now = new Date().toISOString();
    const emb = await this.embed(clean);
    const res = await this.db
      .prepare(
        `INSERT INTO episodic_memories (summary, entities, importance, access_count, archived, embedding_json, created_at, last_accessed_at)
         VALUES (?, ?, ?, 0, 0, ?, ?, ?)`
      )
      .bind(clean, JSON.stringify(entities), importance, JSON.stringify(emb), now, now)
      .run();
    const id = Number(res.meta?.last_row_id || 0);
    if (this.vec && id > 0) {
      try {
        await this.vec.upsert([
          { id: String(id), values: emb, metadata: { summary: clean.slice(0, 200), importance } },
        ]);
      } catch (err) {
        logJson("warn", "Vectorize upsert skipped", {
          error: err instanceof Error ? err.message : String(err),
        });
      }
    }
    return id;
  }

  async listEpisodicMemories(limit = 25, includeArchived = false): Promise<Array<Record<string, unknown>>> {
    await this.ensureSchema();
    const sql = includeArchived
      ? `SELECT id, summary, entities, importance, access_count, archived, created_at, last_accessed_at FROM episodic_memories ORDER BY id DESC LIMIT ?`
      : `SELECT id, summary, entities, importance, access_count, archived, created_at, last_accessed_at FROM episodic_memories WHERE archived = 0 ORDER BY id DESC LIMIT ?`;
    const res = await this.db.prepare(sql).bind(limit).all();
    return res.results || [];
  }

  async linkEntities(src: string, relation: string, dst: string, weight = 1.0): Promise<void> {
    await this.ensureSchema();
    await this.db
      .prepare(
        `INSERT INTO kg_edges (src_entity, relation, dst_entity, weight, updated_at)
         VALUES (?, ?, ?, ?, ?)
         ON CONFLICT(src_entity, relation, dst_entity) DO UPDATE SET weight = weight + excluded.weight, updated_at = excluded.updated_at`
      )
      .bind(
        src.trim().toLowerCase(),
        relation.trim().toLowerCase(),
        dst.trim().toLowerCase(),
        weight,
        new Date().toISOString()
      )
      .run();
  }

  async getKgNeighbors(seeds: string[], hops = 2, limit = 20): Promise<Array<Record<string, unknown>>> {
    await this.ensureSchema();
    const cleanSeeds = seeds.map((s) => s.trim().toLowerCase()).filter(Boolean);
    if (!cleanSeeds.length) return [];
    const seenIds = new Set<number>();
    const results: Array<Record<string, unknown>> = [];
    let frontier = [...cleanSeeds];

    for (let h = 0; h < Math.max(1, Math.min(3, hops)); h++) {
      if (!frontier.length) break;
      const nextFrontier = new Set<string>();
      const batch = frontier.slice(0, 8);
      for (const term of batch) {
        const res = await this.db
          .prepare(
            `SELECT * FROM kg_edges WHERE lower(src_entity) = ? OR lower(dst_entity) = ? ORDER BY weight DESC LIMIT ?`
          )
          .bind(term, term, limit)
          .all();
        for (const row of res.results || []) {
          const rid = Number(row.id);
          if (!seenIds.has(rid)) {
            seenIds.add(rid);
            results.push(row);
            const src = String(row.src_entity || "").toLowerCase();
            const dst = String(row.dst_entity || "").toLowerCase();
            if (src && !cleanSeeds.includes(src)) nextFrontier.add(src);
            if (dst && !cleanSeeds.includes(dst)) nextFrontier.add(dst);
          }
        }
      }
      frontier = Array.from(nextFrontier);
    }
    return results.slice(0, limit);
  }

  async recall(
    query: string,
    topK = 5
  ): Promise<{
    beliefs: Array<Record<string, unknown>>;
    episodes: Array<Record<string, unknown>>;
    graph: Array<Record<string, unknown>>;
  }> {
    await this.ensureSchema();
    const qEmb = await this.embed(query);
    const words = (query || "")
      .toLowerCase()
      .split(/\W+/)
      .filter((w) => w.length >= 3);

    // 1. Semantic Beliefs (keyword-matched, with fallback to core recent beliefs)
    const allBeliefs = await this.listSemanticBeliefs("", 40);
    const keywordBeliefs = allBeliefs.filter((b) => {
      const txt = `${b.subject} ${b.key} ${b.value}`.toLowerCase();
      return words.length === 0 || words.some((w) => txt.includes(w));
    });
    const matchedBeliefs = (keywordBeliefs.length > 0 ? keywordBeliefs : allBeliefs.slice(0, 3)).slice(0, topK);

    // 2. Vectorize IDs first (if bound & supported), then score D1 rows with recency decay
    const vecScores = new Map<number, number>();
    if (this.vec) {
      try {
        const vRes = await this.vec.query(qEmb, { topK: Math.max(8, topK * 2) });
        for (const match of vRes.matches || []) {
          const id = Number(match.id);
          if (Number.isFinite(id)) vecScores.set(id, Number(match.score || 0));
        }
      } catch {
        // Fallback smoothly to D1 embedding vectors in dev/Vitest
      }
    }

    const rowsRes = await this.db
      .prepare(`SELECT * FROM episodic_memories WHERE archived = 0 ORDER BY id DESC LIMIT 120`)
      .all();
    const nowMs = Date.now();
    const scored = (rowsRes.results || []).map((row) => {
      const id = Number(row.id);
      let sim = vecScores.get(id) ?? 0;
      if (!vecScores.has(id) && typeof row.embedding_json === "string") {
        try {
          const arr = JSON.parse(row.embedding_json) as number[];
          sim = cosineSim(qEmb, arr);
        } catch {
          sim = 0;
        }
      }
      const lastMs = Date.parse(String(row.last_accessed_at || row.created_at || "")) || nowMs;
      const daysAgo = Math.max(0, (nowMs - lastMs) / 86_400_000);
      const recency = Math.exp(-daysAgo * 0.08);
      const imp = Math.min(1, Number(row.importance || 5) / 10);
      const summaryLow = String(row.summary || "").toLowerCase();
      const lexBonus = words.some((w) => summaryLow.includes(w)) ? 0.18 : 0;
      const score = Number((0.55 * sim + 0.25 * recency + 0.2 * imp + lexBonus).toFixed(3));
      return {
        id,
        summary: row.summary,
        importance: row.importance,
        access_count: row.access_count,
        created_at: row.created_at,
        entities: row.entities,
        score,
      };
    });
    scored.sort((a, b) => b.score - a.score);
    const topEpisodes = scored.slice(0, topK);

    // Spacing-effect reinforcement
    const nowIso = new Date().toISOString();
    for (const ep of topEpisodes) {
      await this.db
        .prepare(`UPDATE episodic_memories SET access_count = access_count + 1, last_accessed_at = ? WHERE id = ?`)
        .bind(nowIso, ep.id)
        .run();
    }

    const seeds = new Set<string>(words.slice(0, 4));
    for (const b of matchedBeliefs) seeds.add(String(b.subject || "").toLowerCase());
    const graph = await this.getKgNeighbors(Array.from(seeds), 2, 12);

    return { beliefs: matchedBeliefs, episodes: topEpisodes, graph };
  }

  async buildContextBlock(query: string): Promise<string> {
    if (!query.trim()) return "";
    const { beliefs, episodes, graph } = await this.recall(query, 4);
    const lines: string[] = [];
    if (beliefs.length) {
      lines.push("Beliefs: " + beliefs.map((b) => `${b.subject}.${b.key}=${b.value}`).join("; "));
    }
    if (episodes.length) {
      lines.push("Episodes: " + episodes.map((e) => String(e.summary)).join(" | "));
    }
    if (graph.length) {
      lines.push("Graph: " + graph.slice(0, 5).map((g) => `${g.src_entity}-${g.relation}->${g.dst_entity}`).join("; "));
    }
    return lines.join("\n").slice(0, 700);
  }

  async consolidateSleepCycle(): Promise<{ processed: number; archived: number }> {
    await this.ensureSchema();
    const curRow = await this.db
      .prepare(`SELECT v FROM kv_meta WHERE k = 'consolidation_cursor'`)
      .first<{ v: string }>();
    const cursor = Number(curRow?.v || "0");
    const rowsRes = await this.db
      .prepare(`SELECT * FROM interactions WHERE id > ? ORDER BY id ASC LIMIT 25`)
      .bind(cursor)
      .all();
    const rows = rowsRes.results || [];
    let maxId = cursor;
    let processed = 0;

    for (const row of rows) {
      maxId = Math.max(maxId, Number(row.id));
      const u = String(row.user_input || "").trim();
      const r = String(row.response || "").trim();
      if (u.length >= 12 && !u.toLowerCase().startsWith("yes")) {
        await this.recordEpisode(`User: ${u.slice(0, 120)} -> ${r.slice(0, 120)}`, 5.5);
        processed += 1;
      }
    }

    if (maxId > cursor) {
      await this.db
        .prepare(`INSERT INTO kv_meta (k, v) VALUES ('consolidation_cursor', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v`)
        .bind(String(maxId))
        .run();
    }

    // Archive stale low-importance memories older than 30 days
    const cutoff = new Date(Date.now() - 30 * 86_400_000).toISOString();
    const arch = await this.db
      .prepare(`UPDATE episodic_memories SET archived = 1 WHERE archived = 0 AND importance < 3.5 AND last_accessed_at < ?`)
      .bind(cutoff)
      .run();

    return { processed, archived: Number(arch.meta?.changes || 0) };
  }
}
