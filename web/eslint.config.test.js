// @vitest-environment node
import {
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  rmSync,
  symlinkSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { ESLint } from "eslint";
import { afterAll, expect, test } from "vitest";

const project = mkdtempSync(join(tmpdir(), "shiso-layers-"));
mkdirSync(join(project, "src/features/alpha/deep"), { recursive: true });
mkdirSync(join(project, "src/features/beta"), { recursive: true });
copyFileSync(
  new URL("./eslint.config.js", import.meta.url),
  join(project, "eslint.config.js"),
);
symlinkSync(
  fileURLToPath(new URL("./node_modules", import.meta.url)),
  join(project, "node_modules"),
);
const eslint = new ESLint({ cwd: project });
afterAll(() => rmSync(project, { recursive: true }));

test.each([
  ["api/a.ts", 'export { value } from "../lib/value";', 1],
  ["lib/a.ts", 'export { value } from "@/components/value";', 1],
  ["components/a.ts", 'export { value } from "../features/alpha/value";', 1],
  ["features/alpha/a.ts", 'export { value } from "../beta/value";', 1],
  ["features/alpha/deep/a.ts", 'export { value } from "../../beta/value";', 1],
  ["features/alpha/a.ts", 'export { value } from "@/features/beta/value";', 1],
  [
    "features/alpha/a.ts",
    'export const load = () => import("../beta/value");',
    1,
  ],
  ["lib/a.ts", 'export const load = () => import("../components/value");', 1],
  ["features/alpha/a.ts", 'export { value } from "@/features/alpha/value";', 0],
  ["features/alpha/deep/a.ts", 'export { value } from "../beta/value";', 0],
  ["features/alpha/a.ts", 'export { value } from "../../components/value";', 0],
  ["components/a.ts", 'export { value } from "../lib/value";', 0],
  ["lib/a.ts", 'export { value } from "../api/value";', 0],
  [
    "components/a.ts",
    'import { useState } from "react"; export function useA(on: boolean) { if (on) useState(0); }',
    1,
  ],
  [
    "components/a.ts",
    'import { useEffect } from "react"; export function useA(a: () => void) { useEffect(() => a(), []); }',
    1,
  ],
  ["components/a.ts", 'export const A = lazy(() => import("./b"));', 1],
  ["components/a.ts", 'export const A = lazy(later(() => import("./b")));', 0],
])("%s: %s", async (path, source, errors) => {
  const [result] = await eslint.lintText(source, {
    filePath: join(project, "src", path),
  });
  expect(result.errorCount).toBe(errors);
});
