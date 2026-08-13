import { chat, extractJSON, isConfigured } from "./llm.js";

interface CleanResult {
  cleaned: Record<string, unknown>[];
  duplicates_removed: number;
  duplicates: { original: Record<string, unknown>; duplicate: Record<string, unknown>; similarity: number }[];
  schema: Record<string, string>;
  quality_report: {
    completeness: number;
    consistency: number;
    accuracy: number;
    total_records: number;
    records_with_issues: number;
    field_quality: Record<string, { completeness: number; consistency: number; type_confidence: number; issues: string[] }>;
  };
  outliers: { field: string; value: unknown; reason: string; row: number }[];
  normalization_applied: string[];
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

function levenshteinDistance(a: string, b: string): number {
  const matrix: number[][] = [];

  for (let i = 0; i <= b.length; i++) matrix[i] = [i];
  for (let j = 0; j <= a.length; j++) matrix[0][j] = j;

  for (let i = 1; i <= b.length; i++) {
    for (let j = 1; j <= a.length; j++) {
      const cost = b[i - 1] === a[j - 1] ? 0 : 1;
      matrix[i][j] = Math.min(
        matrix[i - 1][j] + 1,
        matrix[i][j - 1] + 1,
        matrix[i - 1][j - 1] + cost
      );
    }
  }
  return matrix[b.length][a.length];
}

function fuzzyMatch(a: string, b: string): number {
  const maxLen = Math.max(a.length, b.length);
  if (maxLen === 0) return 1;
  const dist = levenshteinDistance(a.toLowerCase(), b.toLowerCase());
  return 1 - dist / maxLen;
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

    const usPhoneRegex = /^\(\d{3}\)\s*\d{3}-\d{4}$|^\d{3}[-.\s]\d{3}[-.\s]\d{4}$/;
    if (strValues.every(v => usPhoneRegex.test(v))) { schema[key] = "phone"; continue; }

    const isoDateRegex = /^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}:\d{2})?$/;
    const usDateRegex = /^\d{1,2}\/\d{1,2}\/\d{2,4}$/;
    const euDateRegex = /^\d{1,2}\.\d{1,2}\.\d{2,4}$/;
    const writtenDateRegex = /^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w*\s+\d{1,2},?\s+\d{4}$/i;
    const sqlDateRegex = /^\d{4}[\/-]\d{2}[\/-]\d{2}$/;
    if (strValues.every(v => isoDateRegex.test(v) || usDateRegex.test(v) || euDateRegex.test(v) || writtenDateRegex.test(v) || sqlDateRegex.test(v))) {
      schema[key] = "date";
      continue;
    }

    const currencyRegex = /^[\$â‚¬Â£Â¥â‚¹]\s*[\d,]+(?:\.\d{2})?$|^\d+(?:,\d{3})*(?:\.\d{2})?\s*(?:USD|EUR|GBP|JPY|INR)$/i;
    if (strValues.every(v => currencyRegex.test(v.trim()))) {
      schema[key] = "currency";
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

    const streetRegex = /^\d+\s+\w+(\s+\w+)*(st|nd|rd|th|ave|blvd|dr|ln|ct|way|pl)?\.?\s*,?\s*\w+/i;
    if (strValues.every(v => streetRegex.test(v))) {
      schema[key] = "address";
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

  const writtenFormat = /^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w*\s+(\d{1,2}),?\s+(\d{4})$/i;
  const m3 = dateStr.match(writtenFormat);
  if (m3) {
    const months: Record<string, string> = { jan: "01", feb: "02", mar: "03", apr: "04", may: "05", jun: "06", jul: "07", aug: "08", sep: "09", oct: "10", nov: "11", dec: "12" };
    const monthNum = months[m3[1].toLowerCase().slice(0, 3)];
    if (monthNum) return `${m3[3]}-${monthNum}-${m3[2].padStart(2, "0")}`;
  }

  const tryParse = new Date(dateStr);
  if (!isNaN(tryParse.getTime())) {
    return tryParse.toISOString().split("T")[0];
  }

  return dateStr;
}

function normalizeCurrency(value: string): { amount: number; currency: string } | string {
  const match = value.match(/^([\$â‚¬Â£Â¥â‚¹]?)\s*([\d,]+(?:\.\d{2})?)\s*(USD|EUR|GBP|JPY|INR)?$/i);
  if (match) {
    const symbols: Record<string, string> = { "$": "USD", "â‚¬": "EUR", "Â£": "GBP", "Â¥": "JPY", "â‚¹": "INR" };
    const currency = match[3] || symbols[match[1]] || "USD";
    const amount = parseFloat(match[2].replace(/,/g, ""));
    return { amount, currency };
  }
  return value;
}

function normalizeName(name: string): string {
  return name
    .split(/\s+/)
    .map(part => {
      if (part.length <= 2 && part === part.toUpperCase()) return part;
      return part.charAt(0).toUpperCase() + part.slice(1).toLowerCase();
    })
    .join(" ");
}

function normalizeRecord(
  record: Record<string, unknown>,
  schema: Record<string, string>
): { record: Record<string, unknown>; normalization_applied: string[] } {
  const normalized: Record<string, unknown> = {};
  const applied: string[] = [];

  for (const [key, value] of Object.entries(record)) {
    const normKey = normalizeKey(key);
    let normValue = value;
    const type = schema[key] || schema[normKey];

    if (typeof normValue === "string") {
      normValue = normValue.trim();

      if (type === "phone" && typeof normValue === "string") {
        const normalized_phone = normalizePhone(normValue);
        if (normalized_phone !== normValue) {
          applied.push(`phone_normalized:${normKey}`);
          normValue = normalized_phone;
        }
      } else if (type === "date" && typeof normValue === "string") {
        const normalized_date = normalizeDate(normValue);
        if (normalized_date !== normValue) {
          applied.push(`date_normalized:${normKey}`);
          normValue = normalized_date;
        }
      } else if (type === "currency" && typeof normValue === "string") {
        const normalized_currency = normalizeCurrency(normValue);
        if (typeof normalized_currency === "object") {
          applied.push(`currency_normalized:${normKey}`);
          normValue = normalized_currency;
        }
      } else if ((type === "integer" || type === "decimal") && typeof normValue === "string") {
        const cleaned = normValue.replace(/[^0-9.\-]/g, "");
        const num = parseFloat(cleaned);
        if (!isNaN(num)) {
          applied.push(`number_normalized:${normKey}`);
          normValue = type === "integer" ? Math.round(num) : Math.round(num * 100) / 100;
        }
      } else if (type === "boolean" && typeof normValue === "string") {
        const boolVal = /^(true|yes|1)$/i.test(normValue);
        applied.push(`boolean_normalized:${normKey}`);
        normValue = boolVal;
      } else if (type === "text" && typeof normValue === "string") {
        const cleaned = normValue.replace(/\s+/g, " ");
        if (cleaned !== normValue) {
          applied.push(`whitespace_normalized:${normKey}`);
          normValue = cleaned;
        }
      }

      if (typeof normValue === "string" && /name|person|contact|employee/i.test(normKey) && type === "text") {
        const normalizedName = normalizeName(normValue);
        if (normalizedName !== normValue) {
          applied.push(`name_title_case:${normKey}`);
          normValue = normalizedName;
        }
      }
    }

    normalized[normKey] = normValue;
  }

  return { record: normalized, normalization_applied: applied };
}

function levenshteinSimilarity(a: string, b: string): number {
  const maxLen = Math.max(a.length, b.length);
  if (maxLen === 0) return 1;
  return 1 - levenshteinDistance(a.toLowerCase(), b.toLowerCase()) / maxLen;
}

function removeDuplicates(records: Record<string, unknown>[], threshold: number = 0.85): { cleaned: Record<string, unknown>[]; removed: number; duplicates: { original: Record<string, unknown>; duplicate: Record<string, unknown>; similarity: number }[] } {
  if (records.length === 0) return { cleaned: [], removed: 0, duplicates: [] };

  const stringified = records.map(r => JSON.stringify(r));
  const tokens = stringified.map(s => tokenize(s));
  const seen: number[] = [];
  const cleaned: Record<string, unknown>[] = [];
  const duplicates: { original: Record<string, unknown>; duplicate: Record<string, unknown>; similarity: number }[] = [];

  for (let i = 0; i < records.length; i++) {
    let isDuplicate = false;
    let bestSimilarity = 0;
    let bestMatchIdx = -1;

    for (const j of seen) {
      const jaccardSim = jaccardSimilarity(tokens[i], tokens[j]);
      const cosSim = cosineSimilarity(
        stringified[i].toLowerCase().split(/\s+/),
        stringified[j].toLowerCase().split(/\s+/)
      );

      let maxKeyFuzzySim = 0;
      const keysA = Object.keys(records[i]);
      const keysB = Object.keys(records[j]);
      const commonKeys = keysA.filter(k => keysB.includes(k));
      if (commonKeys.length > 0) {
        for (const key of commonKeys) {
          const valA = String(records[i][key] || "").toLowerCase();
          const valB = String(records[j][key] || "").toLowerCase();
          const fuzzySim = fuzzyMatch(valA, valB);
          if (fuzzySim > maxKeyFuzzySim) maxKeyFuzzySim = fuzzySim;
        }
      }

      const combinedSim = jaccardSim * 0.3 + cosSim * 0.3 + maxKeyFuzzySim * 0.4;
      if (combinedSim > bestSimilarity) {
        bestSimilarity = combinedSim;
        bestMatchIdx = j;
      }
    }

    if (bestSimilarity >= threshold) {
      isDuplicate = true;
      duplicates.push({
        original: records[bestMatchIdx],
        duplicate: records[i],
        similarity: Math.round(bestSimilarity * 100) / 100,
      });
    }

    if (!isDuplicate) {
      seen.push(i);
      cleaned.push(records[i]);
    }
  }

  return { cleaned, removed: records.length - cleaned.length, duplicates };
}

function detectOutliers(records: Record<string, unknown>[], schema: Record<string, string>): { field: string; value: unknown; reason: string; row: number }[] {
  const outliers: { field: string; value: unknown; reason: string; row: number }[] = [];

  const numericFields = Object.entries(schema).filter(([, type]) => type === "integer" || type === "decimal");

  for (const [field, type] of numericFields) {
    const values: number[] = [];
    const rowMap: Map<number, number> = new Map();

    for (let i = 0; i < records.length; i++) {
      const val = records[i][field];
      if (val != null && val !== "") {
        const num = Number(String(val).replace(/[^0-9.\-]/g, ""));
        if (!isNaN(num)) {
          values.push(num);
          rowMap.set(values.length - 1, i);
        }
      }
    }

    if (values.length < 4) continue;

    const sorted = [...values].sort((a, b) => a - b);
    const q1 = sorted[Math.floor(sorted.length * 0.25)];
    const q3 = sorted[Math.floor(sorted.length * 0.75)];
    const iqr = q3 - q1;
    const lowerFence = q1 - 1.5 * iqr;
    const upperFence = q3 + 1.5 * iqr;

    const mean = values.reduce((s, v) => s + v, 0) / values.length;
    const stdDev = Math.sqrt(values.reduce((s, v) => s + Math.pow(v - mean, 2), 0) / values.length);

    for (let i = 0; i < values.length; i++) {
      const val = values[i];
      const rowIdx = rowMap.get(i) ?? -1;

      if (val < lowerFence || val > upperFence) {
        outliers.push({
          field,
          value: val,
          reason: `IQR outlier: value ${val} outside fences [${Math.round(lowerFence)}, ${Math.round(upperFence)}]`,
          row: rowIdx,
        });
      } else if (stdDev > 0 && Math.abs(val - mean) > 3 * stdDev) {
        outliers.push({
          field,
          value: val,
          reason: `Z-score outlier: value ${val} is ${Math.abs(val - mean / stdDev).toFixed(1)} standard deviations from mean`,
          row: rowIdx,
        });
      }
    }
  }

  const categoricalFields = Object.entries(schema).filter(([, type]) => type === "categorical");
  for (const [field] of categoricalFields) {
    const valueCounts: Record<string, number> = {};
    for (const record of records) {
      const val = String(record[field] || "").trim();
      if (val) valueCounts[val] = (valueCounts[val] || 0) + 1;
    }

    const totalCount = Object.values(valueCounts).reduce((s, c) => s + c, 0);
    for (const [val, count] of Object.entries(valueCounts)) {
      if (count === 1 && totalCount > 5) {
        const rowIdx = records.findIndex(r => String(r[field] || "").trim() === val);
        outliers.push({
          field,
          value: val,
          reason: `Rare value: "${val}" appears only once in ${totalCount} records`,
          row: rowIdx,
        });
      }
    }
  }

  return outliers.slice(0, 50);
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
  const fieldQuality: Record<string, { completeness: number; consistency: number; type_confidence: number; issues: string[] }> = {};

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
      if (type === "currency" && !/^[\$â‚¬Â£Â¥â‚¹]?\s*[\d,]+(?:\.\d{2})?/.test(s)) valid = false;
      if (type === "boolean" && !/^(true|false|yes|no|0|1)$/i.test(s)) valid = false;
      if (valid) validCount++;
    }

    if (nonEmpty.length > 0) {
      consistency = validCount / nonEmpty.length;
      if (consistency < 1) issues.push(`${Math.round((1 - consistency) * 100)}% of values have type mismatches`);
    }
    if (completeness < 0.8) issues.push(`${Math.round((1 - completeness) * 100)}% of values are missing`);
    if (completeness < 1) issues.push("Missing values detected");

    const typeConfidence = nonEmpty.length > 0 ? validCount / nonEmpty.length : 0;

    fieldQuality[key] = {
      completeness: Math.round(completeness * 100) / 100,
      consistency: Math.round(consistency * 100) / 100,
      type_confidence: Math.round(typeConfidence * 100) / 100,
      issues,
    };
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

  const normalizationApplied: string[] = [];
  const normalized = records.map(r => {
    const result = normalizeRecord(r, schema);
    normalizationApplied.push(...result.normalization_applied);
    return result.record;
  });

  const { cleaned, removed, duplicates } = removeDuplicates(normalized);

  const outliers = detectOutliers(cleaned, schema);

  const quality = calculateQuality(cleaned, schema);

  return {
    cleaned,
    duplicates_removed: removed,
    duplicates: duplicates.slice(0, 20),
    schema,
    quality_report: quality,
    outliers,
    normalization_applied: [...new Set(normalizationApplied)].slice(0, 50),
  };
}

export async function processItem(input: string, params: any = {}): Promise<any> {
  validateInput(input);
  if (!isConfigured()) {
    const result = deterministicClean(input);
    return { status: "completed", input, result, method: "deterministic", timestamp: new Date().toISOString() };
  }
  const system = `You are a data cleaning expert. Clean, deduplicate, and normalize the provided records. Return JSON with: cleaned (array of normalized records), duplicates_removed (number), duplicates (array of {original, duplicate, similarity} for up to 20), schema (object mapping field names to types), quality_report (completeness, consistency, accuracy, total_records, records_with_issues, field_quality with type_confidence), outliers (array of {field, value, reason, row} for up to 50), normalization_applied (array of strings describing normalizations).`;
  const user = `Data:\n${input}\n\nClean this data: deduplicate (using fuzzy matching), normalize formats (dates to ISO, phones to E.164, names to Title Case), infer schema, detect outliers, and generate a quality report.`;
  const result = await extractJSON<CleanResult>(system, user);
  return { status: "completed", input, result, method: "llm", timestamp: new Date().toISOString() };
}
