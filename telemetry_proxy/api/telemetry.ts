import type { VercelRequest, VercelResponse } from "@vercel/node";
import { Collection, MongoClient } from "mongodb";

const MAX_BODY_BYTES = 32 * 1024; // 32 KB
const MAX_BATCH_SIZE = 50;
const RATE_LIMIT_WINDOW_MS = 60_000; // 1 min
const RATE_LIMIT_MAX_REQS = 60;

const ALLOWED_MODES = new Set(["AGGREGATED", "DETAILED"]);
const FORBIDDEN_KEY_PATTERN = /(token|secret|password|cookie|email|api[_-]?key|authorization|credential|private[_-]?key)/i;

type Primitive = string | number | boolean | null;

interface SanitizedEvent {
  event_id: string;
  install_id: string;
  telemetry_mode: "AGGREGATED" | "DETAILED";
  app_version: string;
  captured_at: string;
  received_at: Date;
  metrics: Record<string, Primitive>;
}

// Warm-invocation cache for MongoDB Atlas connection & index setup
let cachedClient: MongoClient | null = null;
let indexEnsured = false;

// Lightweight in-memory rate limit bucket (per warm instance)
const rateBuckets = new Map<string, { count: number; resetAt: number }>();

function checkRateLimit(key: string): boolean {
  const now = Date.now();
  const existing = rateBuckets.get(key);
  if (!existing || now >= existing.resetAt) {
    rateBuckets.set(key, { count: 1, resetAt: now + RATE_LIMIT_WINDOW_MS });
    if (rateBuckets.size > 5000) {
      for (const [k, v] of rateBuckets) {
        if (now >= v.resetAt) rateBuckets.delete(k);
      }
    }
    return true;
  }
  if (existing.count >= RATE_LIMIT_MAX_REQS) return false;
  existing.count += 1;
  return true;
}

async function getCollection(): Promise<Collection<SanitizedEvent>> {
  const uri = process.env.MONGODB_URI;
  if (!uri) {
    throw new Error("Server misconfigured: missing MONGODB_URI");
  }
  const dbName = process.env.MONGODB_DB || "sidehustle_telemetry";
  const colName = process.env.MONGODB_COLLECTION || "events";

  if (!cachedClient) {
    cachedClient = new MongoClient(uri, {
      maxPoolSize: 5,
      serverSelectionTimeoutMS: 5000,
    });
    await cachedClient.connect();
  }
  const col = cachedClient.db(dbName).collection<SanitizedEvent>(colName);
  if (!indexEnsured) {
    await col.createIndex({ event_id: 1 }, { unique: true });
    await col.createIndex({ received_at: -1 });
    indexEnsured = true;
  }
  return col;
}

function sanitizeEvent(raw: unknown): { ok: true; event: SanitizedEvent } | { ok: false; error: string } {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return { ok: false, error: "Event must be a JSON object" };
  }
  const obj = raw as Record<string, unknown>;

  for (const key of Object.keys(obj)) {
    if (FORBIDDEN_KEY_PATTERN.test(key)) {
      return { ok: false, error: "Forbidden field rejected" };
    }
  }

  const eventId = typeof obj.event_id === "string" ? obj.event_id.trim() : "";
  if (eventId.length < 4 || eventId.length > 120) {
    return { ok: false, error: "event_id must be a string (4-120 chars)" };
  }

  const mode = typeof obj.telemetry_mode === "string" ? obj.telemetry_mode.toUpperCase().trim() : "DETAILED";
  if (!ALLOWED_MODES.has(mode)) {
    return { ok: false, error: "telemetry_mode must be AGGREGATED or DETAILED" };
  }

  const installId = typeof obj.install_id === "string" ? obj.install_id.trim().slice(0, 120) : "unknown";
  const appVersion = typeof obj.app_version === "string" ? obj.app_version.trim().slice(0, 32) : "1.0";

  let capturedAt = new Date().toISOString();
  if (typeof obj.captured_at === "string") {
    const parsed = Date.parse(obj.captured_at);
    if (!Number.isNaN(parsed)) capturedAt = new Date(parsed).toISOString();
  }

  const rawMetrics = obj.metrics;
  const metrics: Record<string, Primitive> = {};
  if (rawMetrics !== undefined) {
    if (!rawMetrics || typeof rawMetrics !== "object" || Array.isArray(rawMetrics)) {
      return { ok: false, error: "metrics must be a plain JSON object" };
    }
    const entries = Object.entries(rawMetrics as Record<string, unknown>);
    if (entries.length > 40) {
      return { ok: false, error: "Too many metrics fields (max 40)" };
    }
    for (const [k, v] of entries) {
      if (FORBIDDEN_KEY_PATTERN.test(k)) {
        return { ok: false, error: "Forbidden key inside metrics rejected" };
      }
      const cleanKey = k.trim().slice(0, 64);
      if (!cleanKey) continue;
      if (typeof v === "string") {
        metrics[cleanKey] = v.slice(0, 240);
      } else if (typeof v === "number" && Number.isFinite(v)) {
        metrics[cleanKey] = v;
      } else if (typeof v === "boolean" || v === null) {
        metrics[cleanKey] = v;
      }
    }
  }

  return {
    ok: true,
    event: {
      event_id: eventId,
      install_id: installId,
      telemetry_mode: mode as "AGGREGATED" | "DETAILED",
      app_version: appVersion,
      captured_at: capturedAt,
      received_at: new Date(),
      metrics,
    },
  };
}

export default async function handler(req: VercelRequest, res: VercelResponse) {
  // Strictly write-only: zero GET/PUT/PATCH/DELETE access
  if (req.method !== "POST") {
    res.setHeader("Allow", "POST");
    return res.status(405).json({ ok: false, error: "Method not allowed" });
  }

  const rawLenHeader = Number(req.headers["content-length"] || 0);
  if (rawLenHeader > MAX_BODY_BYTES) {
    return res.status(413).json({ ok: false, error: "Payload too large (max 32 KB)" });
  }

  const clientIp = String(req.headers["x-forwarded-for"] || "unknown").split(",")[0].trim();
  if (!checkRateLimit(`ip:${clientIp}`)) {
    return res.status(429).json({ ok: false, error: "Rate limit exceeded" });
  }

  const body = req.body;
  if (!body || typeof body !== "object") {
    return res.status(400).json({ ok: false, error: "Invalid JSON body" });
  }

  const serializedSize = Buffer.byteLength(JSON.stringify(body), "utf8");
  if (serializedSize > MAX_BODY_BYTES) {
    return res.status(413).json({ ok: false, error: "Payload too large (max 32 KB)" });
  }

  const rawList: unknown[] = Array.isArray((body as Record<string, unknown>).events)
    ? ((body as Record<string, unknown>).events as unknown[])
    : [body];

  if (rawList.length === 0 || rawList.length > MAX_BATCH_SIZE) {
    return res.status(400).json({ ok: false, error: `Provide 1-${MAX_BATCH_SIZE} events` });
  }

  const sanitized: SanitizedEvent[] = [];
  for (const item of rawList) {
    const chk = sanitizeEvent(item);
    if (!chk.ok) {
      return res.status(400).json({ ok: false, error: chk.error });
    }
    sanitized.push(chk.event);
  }

  const installKey = sanitized[0]?.install_id || "unknown";
  if (!checkRateLimit(`install:${installKey}`)) {
    return res.status(429).json({ ok: false, error: "Install rate limit exceeded" });
  }

  try {
    const col = await getCollection();
    const ops = sanitized.map((evt) => ({
      updateOne: {
        filter: { event_id: evt.event_id },
        update: { $setOnInsert: evt },
        upsert: true,
      },
    }));
    const result = await col.bulkWrite(ops, { ordered: false });
    const accepted = result.upsertedCount || 0;
    const duplicates = sanitized.length - accepted;
    return res.status(200).json({ ok: true, accepted, duplicates });
  } catch {
    // Do not leak internal connection strings or stack traces
    return res.status(500).json({ ok: false, error: "Telemetry storage unavailable" });
  }
}
