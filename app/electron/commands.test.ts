import { expect, it } from "vitest";
import { runJsonCommand } from "./commands";

it("sends a complete UTF-8 document and the GUI client identifier to the child", async () => {
  const input = "---\ntags: [確認]\n---\nMarkdown\n";
  const result = await runJsonCommand<{ input: string; client: string; encoding: string }>(process.execPath, ["-e", `
    const fs = require("node:fs");
    process.stdout.write(JSON.stringify({ input: fs.readFileSync(0, "utf8"), client: process.env.BINDERY_CLIENT, encoding: process.env.PYTHONIOENCODING }));
  `], { stdin: input, client: "gui" });
  expect(result.output.code).toBe(0);
  expect(result.value).toEqual({ input, client: "gui", encoding: "utf-8" });
});
