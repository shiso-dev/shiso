import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { expect, it } from "vitest";

/** The gate (U5r3c1, decision 0133): every mutating request leaves through api/client.ts, which
 * sets the Idempotency-Key. A `fetch`, an XMLHttpRequest, a beacon or a second openapi client
 * anywhere else is a path on which a retry can create a second record, so this fails. Each
 * allowlisted file says why it sends no mutating request. */
const ALLOWED: Record<string, string> = {
  "api/client.ts":
    "the one place: writeJSON and the typed client's onRequest set the key",
  "api/connection.ts": "GET /healthz, the reachability probe",
  "components/views/export-csv.ts": "GET of a CSV export",
  "features/mail/live.ts": "GET that waits for news of the inbox",
};
const root = join(process.cwd(), "src");
function sources(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name)
      ? [path]
      : [];
  });
}
const files = sources(root).map((path) => ({
  name: relative(root, path).replaceAll("\\", "/"),
  text: readFileSync(path, "utf8"),
}));

it("sends no request outside api/client.ts except the allowlisted reads", () => {
  const offenders = files
    .filter(({ name }) => !(name in ALLOWED))
    .filter(({ text }) =>
      /(?<![.\w])fetch\(|XMLHttpRequest|sendBeacon|openapi-fetch|createClient\(/.test(
        text,
      ),
    )
    .map(({ name }) => name);
  expect(offenders).toEqual([]);
});

it("keeps the allowlisted reads to reads", () => {
  for (const name of Object.keys(ALLOWED).filter(
    (n) => n !== "api/client.ts",
  )) {
    const text = files.find((file) => file.name === name)?.text ?? "";
    expect(text, name).not.toMatch(/method:\s*["'](POST|PATCH|PUT|DELETE)/);
  }
});

it("keeps every allowlisted file in use (no stale reasons)", () => {
  for (const name of Object.keys(ALLOWED))
    expect(files.some((file) => file.name === name)).toBe(true);
});

it("sets the key in client.ts on both paths", () => {
  const text = files.find((file) => file.name === "api/client.ts")!.text;
  expect(text.match(/"Idempotency-Key"/g)?.length).toBeGreaterThanOrEqual(2);
});
