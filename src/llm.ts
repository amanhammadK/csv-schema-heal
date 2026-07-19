import { z } from "zod";

const API_KEY = process.env.OPENAI_API_KEY || "";
const BASE_URL = process.env.OPENAI_BASE_URL || "https://api.openai.com/v1";
const MODEL = process.env.OPENAI_MODEL || "gpt-4o-mini";

export interface ChatMessage {
  role: "system" | "user" | "assistant";
  content: string;
}

export function isConfigured(): boolean {
  return Boolean(API_KEY);
}

export async function chat(messages: ChatMessage[], temperature = 0.2): Promise<string> {
  if (!API_KEY) {
    throw new Error("OPENAI_API_KEY is required. Set it in your environment to enable LLM features.");
  }
  const response = await fetch(`${BASE_URL}/chat/completions`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${API_KEY}`,
    },
    body: JSON.stringify({ model: MODEL, messages, temperature }),
  });
  if (!response.ok) {
    const text = await response.text();
    throw new Error(`LLM API error ${response.status}: ${text}`);
  }
  const data = await response.json();
  return data.choices?.[0]?.message?.content ?? "";
}

export async function extractJSON<T>(system: string, user: string, temperature = 0.1): Promise<T> {
  const content = await chat(
    [
      { role: "system", content: system + "\nReturn ONLY valid JSON, no prose, no markdown fences." },
      { role: "user", content: user },
    ],
    temperature
  );
  const cleaned = content.replace(/^```(?:json)?/i, "").replace(/```$/i, "").trim();
  try {
    return JSON.parse(cleaned) as T;
  } catch {
    const match = cleaned.match(/\{[\s\S]*\}/);
    if (match) return JSON.parse(match[0]) as T;
    throw new Error("LLM did not return valid JSON");
  }
}
