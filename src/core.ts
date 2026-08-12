import { chat, extractJSON, isConfigured } from "./llm.js";

interface CleanResult {
  cleaned: Record<string, unknown>[];
  duplicates_removed: number;
  schema: Record<string, string>;
  quality_report: {
    completeness: number;
    consistency: number;
    accuracy: number;
    total_records: number;
    records_with_issues: number;
    field_quality: Record<string, { completeness: number; consistency: number; issues: string[] }>;
  };
}

function validateInput(input: string): void {
  if (!input || typeof input !== "string") {
    throw new Error("Input must be a non-empty JSON string of records");
  }
}

function normalizeKey(key: string): string {
  return key
    .trim()
    .toLowerCase()
    .replace(/\s+/g, "_")
    .replace(/[^a-z0-9_]/g, "");
}

function tokenize(text: string): Set<string> {
  const lower = text.toLowerCase().replace(/[^\w\s]/g, " ");
  return new Set(lower.split(/\s+/).filter(w => w.length > 1));
}

function jaccardSimilarity(setA: Set<string>, setB: Set<string>): number {
  if (setA.size === 0 && setB.size === 0) return 1;
  const intersection = new Set([...setA].filter(x => setB.has(x)));
  const union = new Set([...setA, ...setB]);
  return union.size === 0 ? 0 : intersection.size / union.size;
}

function cosineSimilarity(tokensA: string[], tokensB: string[]): number {
  const freqA: Record<string, number> = {};
  const freqB: Record<string, number> = {};
  for (const t of tokensA) freqA[t] = (freqA[t] || 0) + 1;
  for (const t of tokensB) freqB[t] = (freqB[t] || 0) + 1;

  const allTokens = new Set([...Object.keys(freqA), ...Object.keys(freqB)]);
  let dot = 0, magA = 0, magB = 0;
  for (const t of allTokens) {
    const a = freqA[t] || 0;
    const b = freqB[t] || 0;
    dot += a * b;
    magA += a * a;
    magB += b * b;
  }
  const denom = Math.sqrt(magA) * Math.sqrt(magB);
  return denom === 0 ? 0 : dot / denom;
}

function detectSchema(records: Record<string, unknown>[]): Record<string, string> {
  if (records.length === 0) return {};
  const keys = Object.keys(records[0]);
  const schema: Record<string, string> = {};

  for (const key of keys) {
    const values = records.map(r => r[key]).filter(v => v != null && v !== "");
    if (values.length === 0) { schema[key] = "text"; continue; }

    const strValues = values.map(String);

    const emailRegex = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
    if (strValues.every(v => emailRegex.test(v))) { schema[key] = "email"; continue; }

    const phoneRegex = /^[\+]?[\d\s\-\(\)]{7,15}$/;
    if (strValues.every(v => phoneRegex.test(v.replace(/\s/g, "")))) { schema[key] = "phone"; continue; }

    const isoDateRegex = /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2})?$/;
    const usDateRegex = /^\d{1,2}\/\d{1,2}\/\d{2,4}$/;
    const euDateRegex = /^\d{1,2}\.\d{1,2}\.\d{2,4}$/;
    if (strValues.every(v => isoDateRegex.test(v) || usDateRegex.test(v) || euDateRegex.test(v))) {
      schema[key] = "date";
      continue;
    }

    const numValues = values.map(v => Number(String(v).replace(/[^0-9.\-]/g, "")));
    const numericCount = numValues.filter(n => !isNaN(n)).length;
    if (numericCount / values.length > 0.8) {
      const hasDecimals = numValues.some(n => n !== Math.floor(n));
      schema[key] = hasDecimals ? "decimal" : "integer";
      continue;
    }

    const boolValues = strValues.map(v => /^(true|false|yes|no|0|1)$/i.test(v));
    if (boolValues.filter(Boolean).length / values.length > 0.8) {
      schema[key] = "boolean";
      continue;
    }

    const uniqueValues = new Set(strValues);
    const cardinalityRatio = uniqueValues.size / strValues.length;
    if (cardinalityRatio < 0.1 && uniqueValues.size <= 20) {
      schema[key] = "categorical";
      continue;
    }

    schema[key] = "text";
  }

  return schema;
}

function normalizePhone(phone: string): string {
  const digits = phone.replace(/\D/g, "");
  if (digits.length === 10) return `+1${digits}`;
  if (digits.length === 11 && digits.startsWith("1")) return `+${digits}`;
  if (digits.length >= 10) return `+${digits.slice(-10)}`;
  return phone;
}

function normalizeDate(dateStr: string): string {
  const usFormat = /^(\d{1,2})\/(\d{1,2})\/(\d{2,4})$/;
  const m1 = dateStr.match(usFormat);
  if (m1) {
    let year = m1[3];
    if (year.length === 2) year = (parseInt(year) > 50 ? "19" : "20") + year;
    return `${year}-${m1[1].padStart(2, "0")}-${m1[2].padStart(2, "0")}`;
  }

  const euFormat = /^(\d{1,2})\.(\d{1,2})\.(\d{2,4})$/;
  const m2 = dateStr.match(euFormat);
  if (m2) {
    let year = m2[3];
    if (year.length === 2) year = (parseInt(year) > 50 ? "19" : "20") + year;
    return `${year}-${m2[2].padStart(2, "0")}-${m2[1].padStart(2, "0")}`;
  }

  const tryParse = new Date(dateStr);
  if (!isNaN(tryParse.getTime())) {
    return tryParse.toISOString().split("T")[0];
  }

  return dateStr;
}

function normalizeRecord(
  record: Record<string, unknown>,
  schema: Record<string, string>
): Record<string, unknown> {
  const normalized: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(record)) {
    const normKey = normalizeKey(key);
    let normValue = value;
    const type = schema[key] || schema[normKey];

    if (typeof normValue === "string") {
      normValue = normValue.trim();

      if (type === "phone" && typeof normValue === "string") {
        normValue = normalizePhone(normValue);
      } else if (type === "date" && typeof normValue === "string") {
        normValue = normalizeDate(normValue);
      } else if (type === "decimal" || type === "integer") {
        const cleaned = String(normValue).replace(/[^0-9.\-]/g, "");
        const num = parseFloat(cleaned);
        normValue = isNaN(num) ? normValue : (type === "integer" ? Math.round(num) : Math.round(num * 100) / 100);
      } else if (type === "boolean") {
        normValue = /^(true|yes|1)$/i.test(String(normValue));
      }

      if (typeof normValue === "string") {
        normValue = normValue.replace(/\s+/g, " ");
      }
    }

    normalized[normKey] = normValue;
  }
  return normalized;
}

function removeDuplicates(records: Record<string, unknown>[], threshold: number = 0.85): { cleaned: Record<string, unknown>[]; removed: number } {
  if (records.length === 0) return { cleaned: [], removed: 0 };

  const stringified = records.map(r => JSON.stringify(r));
  const tokens = stringified.map(s => tokenize(s));
  const seen: number[] = [];
  const cleaned: Record<string, unknown>[] = [];

  for (let i = 0; i < records.length; i++) {
    let isDuplicate = false;
    for (const j of seen) {
      const sim = jaccardSimilarity(tokens[i], tokens[seen.indexOf(j)]);
      const cosSim = cosineSimilarity(
        stringified[i].toLowerCase().split(/\s+/),
        stringified[j].toLowerCase().split(/\s+/)
      );
      const combinedSim = sim * 0.6 + cosSim * 0.4;
      if (combinedSim >= threshold) {
        isDuplicate = true;
        break;
      }
    }
    if (!isDuplicate) {
      seen.push(i);
      cleaned.push(records[i]);
    }
  }

  return { cleaned, removed: records.length - cleaned.length };
}

function calculateQuality(
  records: Record<string, unknown>[],
  schema: Record<string, string>
): CleanResult["quality_report"] {
  if (records.length === 0) {
    return {
      completeness: 0, consistency: 0, accuracy: 0,
      total_records: 0, records_with_issues: 0,
      field_quality: {},
    };
  }

  const keys = Object.keys(schema);
  let totalCells = 0;
  let filledCells = 0;
  let recordsWithIssues = 0;
  const fieldQuality: Record<string, { completeness: number; consistency: number; issues: string[] }> = {};

  for (const key of keys) {
    const values = records.map(r => r[key]);
    const nonEmpty = values.filter(v => v != null && v !== "" && v !== undefined);
    const completeness = nonEmpty.length / values.length;

    const issues: string[] = [];
    let consistency = 1;

    const type = schema[key];
    let validCount = 0;

    for (const v of nonEmpty) {
      const s = String(v);
      let valid = true;
      if (type === "email" && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(s)) valid = false;
      if (type === "phone" && !/^[\+]?[\d\s\-\(\)]{7,15}$/.test(s.replace(/\s/g, ""))) valid = false;
      if (type === "date" && isNaN(new Date(s).getTime())) valid = false;
      if ((type === "integer" || type === "decimal") && isNaN(Number(s.replace(/[^0-9.\-]/g, "")))) valid = false;
      if (valid) validCount++;
    }

    if (nonEmpty.length > 0) {
      consistency = validCount / nonEmpty.length;
      if (consistency < 1) issues.push(`${Math.round((1 - consistency) * 100)}% of values have type mismatches`);
    }
    if (completeness < 0.8) issues.push(`${Math.round((1 - completeness) * 100)}% of values are missing`);
    if (completeness < 1) issues.push("Missing values detected");

    fieldQuality[key] = { completeness: Math.round(completeness * 100) / 100, consistency: Math.round(consistency * 100) / 100, issues };
    totalCells += values.length;
    filledCells += nonEmpty.length;
  }

  for (const record of records) {
    const missingFields = keys.filter(k => record[k] == null || record[k] === "");
    if (missingFields.length > 0) recordsWithIssues++;
  }

  return {
    completeness: Math.round((filledCells / Math.max(totalCells, 1)) * 100) / 100,
    consistency: Math.round((keys.reduce((s, k) => s + fieldQuality[k].consistency, 0) / Math.max(keys.length, 1)) * 100) / 100,
    accuracy: Math.round((keys.reduce((s, k) => s + (fieldQuality[k].completeness * fieldQuality[k].consistency), 0) / Math.max(keys.length, 1)) * 100) / 100,
    total_records: records.length,
    records_with_issues: recordsWithIssues,
    field_quality: fieldQuality,
  };
}

function deterministicClean(data: string): CleanResult {
  const records: Record<string, unknown>[] = JSON.parse(data);
  if (!Array.isArray(records) || records.length === 0) {
    throw new Error("Input must be a non-empty JSON array of records");
  }

  const schema = detectSchema(records);

  const normalized = records.map(r => normalizeRecord(r, schema));

  const { cleaned, removed } = removeDuplicates(normalized);

  const quality = calculateQuality(cleaned, schema);

  return {
    cleaned,
    duplicates_removed: removed,
    schema,
    quality_report: quality,
  };
}

export async function processItem(input: string, params: any = {}): Promise<any> {
  validateInput(input);
  if (!isConfigured()) {
    const result = deterministicClean(input);
    return { status: "completed", input, result, method: "deterministic", timestamp: new Date().toISOString() };
  }
  const system = `You are a data cleaning expert. Clean, deduplicate, and normalize the provided records. Return JSON with: cleaned (array of normalized records), duplicates_removed (number), schema (object mapping field names to types), quality_report (completeness, consistency, accuracy, total_records, records_with_issues, field_quality).`;
  const user = `Data:\n${input}\n\nClean this data: deduplicate, normalize formats, infer schema, and generate a quality report.`;
  const result = await extractJSON<CleanResult>(system, user);
  return { status: "completed", input, result, method: "llm", timestamp: new Date().toISOString() };
}
