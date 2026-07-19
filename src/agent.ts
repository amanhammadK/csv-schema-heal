import { chat, extractJSON, isConfigured } from "./llm.js";
interface CleanResult {
  cleaned: Record<string, unknown>[];
  removed: number;
  normalizedFields: string[];
}

function normalizeRecord(r: Record<string, any>): Record<string, any> {
  const out: Record<string, any> = {};
  for (const [k, v] of Object.entries(r)) {
    const key = k.trim().toLowerCase().replace(/\s+/g, "_");
    out[key] = typeof v === "string" ? v.trim() : v;
  }
  return out;
}

export async function clean(data: string, rules?: string): Promise<CleanResult> {
  let records: Record<string, any>[];
  try {
    records = JSON.parse(data);
  } catch {
    throw new Error("data must be a JSON array of records");
  }
  if (!Array.isArray(records)) throw new Error("data must be a JSON array");
  const seen = new Set<string>();
  const cleaned: Record<string, any>[] = [];
  for (const rec of records) {
    const norm = normalizeRecord(rec);
    const sig = JSON.stringify(norm);
    if (seen.has(sig)) continue;
    seen.add(sig);
    cleaned.push(norm);
  }
  const normalizedFields = cleaned.length ? Object.keys(cleaned[0]) : [];
  return { cleaned, removed: records.length - cleaned.length, normalizedFields };
}

export async function run(args: any): Promise<any> {
  const result = await clean(args.data, args.rules);
  return result;
}
