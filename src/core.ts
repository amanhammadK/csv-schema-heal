import { chat, extractJSON, isConfigured } from "./llm.js";

interface CleanResult {
  cleaned: Record<string, unknown>[];
  removed: number;
  normalizedFields: string[];
}

function validateInput(input: string): void {
  if (!input || typeof input !== "string") {
    throw new Error("Input must be a non-empty JSON string");
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(input);
  } catch {
    throw new Error("Input must be valid JSON");
  }
  if (!Array.isArray(parsed)) {
    throw new Error("Input must be a JSON array of records");
  }
  if (parsed.length === 0) {
    throw new Error("Input array must not be empty");
  }
}

function normalizeRecord(record: Record<string, any>): Record<string, any> {
  const normalized: Record<string, any> = {};
  for (const [key, value] of Object.entries(record)) {
    const normKey = key.trim().toLowerCase().replace(/\s+/g, "_").replace(/[^a-z0-9_]/g, "");
    let normValue = value;
    if (typeof value === "string") {
      normValue = value.trim().replace(/\s+/g, " ");
      const dateMatch = normValue.match(/^(\d{1,2})[\/\-](\d{1,2})[\/\-](\d{4})$/);
      if (dateMatch) {
        normValue = `${dateMatch[3]}-${dateMatch[1].padStart(2, "0")}-${dateMatch[2].padStart(2, "0")}`;
      }
      const numMatch = normValue.match(/^[\$£€]?\s*([\d,]+\.?\d*)$/);
      if (numMatch) {
        normValue = parseFloat(numMatch[1].replace(/,/g, ""));
      }
    }
    normalized[normKey] = normValue;
  }
  return normalized;
}

function recordSignature(record: Record<string, any>): string {
  return JSON.stringify(Object.entries(record).sort(([a], [b]) => a.localeCompare(b)));
}

function deterministicClean(data: string): CleanResult {
  const records: Record<string, any>[] = JSON.parse(data);
  const seen = new Set<string>();
  const cleaned: Record<string, any>[] = [];
  for (const record of records) {
    const normalized = normalizeRecord(record);
    const sig = recordSignature(normalized);
    if (seen.has(sig)) continue;
    for (const value of Object.values(normalized)) {
      if (value === null || value === undefined || value === "") continue;
    }
    seen.add(sig);
    cleaned.push(normalized);
  }
  const normalizedFields = cleaned.length > 0 ? Object.keys(cleaned[0]) : [];
  return { cleaned, removed: records.length - cleaned.length, normalizedFields };
}

export async function processItem(input: string, params: any = {}): Promise<any> {
  validateInput(input);
  if (!isConfigured()) {
    const result = deterministicClean(input);
    return { status: "completed", input, result, method: "deterministic", timestamp: new Date().toISOString() };
  }
  const system = "You are a data engineer. Clean, deduplicate, and normalize the provided JSON records.";
  const user = `Data:\n${input}\n\nRules: ${params.rules || "standard cleaning"}`;
  const result = await extractJSON<CleanResult>(system, user);
  return { status: "completed", input, result, method: "llm", timestamp: new Date().toISOString() };
}
