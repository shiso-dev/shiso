import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { expect, it } from "vitest";

// Every lookup is a `registry.category(...)` (decision 0168 point 3). A plain `registry<T>()` or
// `createRegistry` is a second kind of registry; the only uses outside `lib/registry.ts` are the
// ones listed here, each with its reason.
const NOT_LOOKUPS: Record<string, string> = {
  "lib/registry.test.ts": "tests createRegistry itself",
  "lib/registryKinds.test.ts": "names the pattern it forbids",
};

const files = (dir: string): string[] =>
  readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
    e.isDirectory()
      ? files(path.join(dir, e.name))
      : /\.tsx?$/.test(e.name)
        ? [path.join(dir, e.name)]
        : [],
  );

it("has no plain registry() outside lib/registry.ts", () => {
  const src = path.resolve(__dirname, "..");
  const plain = /\bcreateRegistry\b|\bregistry\s*(<[^(]*>)?\s*\(\s*\)/;
  const found = files(src)
    .map((f) => path.relative(src, f).split(path.sep).join("/"))
    .filter(
      (f) =>
        f !== "lib/registry.ts" &&
        !(f in NOT_LOOKUPS) &&
        plain.test(readFileSync(path.join(src, f), "utf8")),
    );
  expect(found).toEqual([]);
});
