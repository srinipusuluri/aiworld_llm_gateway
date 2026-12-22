// npm i openai ; run with: npx tsx openai_node.ts
import OpenAI from "openai";

const client = new OpenAI({
  baseURL: process.env.GATEWAY_URL!.replace(/\/+$/, "") + "/v1",
  apiKey: process.env.GATEWAY_API_KEY!,
});
const model = process.env.GATEWAY_MODEL ?? "fast";

const res = await client.chat.completions.create({
  model,
  messages: [{ role: "user", content: "Say hello in five words." }],
  // @ts-expect-error gateway-specific options
  gateway: { pii_mode: "redact" },
});
console.log(res.choices[0].message.content, (res as any).gateway);

const stream = await client.chat.completions.create({ model, messages: [{ role: "user", content: "Count to 5." }], stream: true });
for await (const c of stream) process.stdout.write(c.choices[0]?.delta?.content ?? "");
console.log();
