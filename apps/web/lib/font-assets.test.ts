import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { test } from "node:test";

test("monospace font is bundled with resolvable local assets, not fetched by next/font", () => {
  const require = createRequire(import.meta.url);
  const stylesheet = require.resolve("@fontsource-variable/jetbrains-mono/wght.css");
  const css = readFileSync(stylesheet, "utf8");
  const layout = readFileSync(new URL("../app/layout.tsx", import.meta.url), "utf8");
  const globals = readFileSync(new URL("../app/globals.css", import.meta.url), "utf8");

  assert.ok(layout.includes('import "@fontsource-variable/jetbrains-mono/wght.css"'));
  assert.ok(!layout.includes("JetBrains_Mono"));
  assert.ok(globals.includes('--font-mono: "JetBrains Mono Variable"'));
  const sources = [...css.matchAll(/url\(([^)]+)\)/g)].map((match) => match[1]);
  assert.ok(sources.length > 0);
  for (const source of sources) {
    assert.ok(source.startsWith("./files/") && source.endsWith(".woff2"));
    assert.ok(existsSync(resolve(dirname(stylesheet), source)), `Missing bundled font: ${source}`);
  }
});
