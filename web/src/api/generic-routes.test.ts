import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "vitest";

// The old per-model API paths (MOD0 part 3): every call goes to /api/v1/models/<model>/.
const OLD_PREFIXES = [
  "clients",
  "projects",
  "environments",
  "operations",
  "hosts",
  "resources",
  "scans",
  "discovery",
  "relations",
  "proposals",
  "users",
  "grants",
  "invitations",
  "role-settings",
  "service-accounts",
  "saved-filters",
];
const OLD = new RegExp(`/api/v1/(${OLD_PREFIXES.join("|")})(?![\\w-])`);

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sources(path);
    return /\.tsx?$/.test(name) &&
      !/\.test\.tsx?$/.test(name) &&
      name !== "schema.d.ts"
      ? [path]
      : [];
  });
}

test("nothing in web/src calls an old model path", () => {
  const found = sources("src").flatMap((path) =>
    readFileSync(path, "utf8")
      .split("\n")
      .flatMap((line, i) =>
        OLD.test(line) ? [`${path}:${i + 1}: ${line.trim()}`] : [],
      ),
  );
  expect(found).toEqual([]);
});
