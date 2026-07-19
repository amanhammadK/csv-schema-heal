import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { z } from "zod";
import { run } from "./agent.js";

export const server = new Server(
  { name: "data-cleaner-agent", version: "1.0.0" },
  { capabilities: { tools: {} } }
);

server.setRequestHandler("list_tools", async () => ({
  tools: [
    {
      name: "clean_data",
      description: "Clean a dataset: dedupe, normalize fields, drop invalid rows",
      inputSchema: {
        type: "object",
        properties: {
          data: { type: "string", description: "JSON array of records as a string" },
          rules: { type: "string", description: "Optional cleaning rules" },
        },
        required: ["data"],
      },
    },
  ],
}));

server.setRequestHandler("call_tool", async (request) => {
  const { name, arguments: args } = request.params;
  if (name === "clean_data") {
    const result = await run(args);
    return { content: [{ type: "text", text: JSON.stringify(result, null, 2) }] };
  }
  throw new Error("Unknown tool");
});
