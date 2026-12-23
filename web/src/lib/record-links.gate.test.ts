import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { expect, it } from "vitest";

/** The gate (SCREENFIX): a link to a record goes through `RecordLink`, which carries the
 * breadcrumb trail. A `<Link>` or `navigate({ to })` whose path is built from a record id is a
 * second mechanism, so this fails. Each exception below says why it is not a record link. */
const ALLOWED: Record<string, string> = {
  "components/views/RecordLink.tsx": "the shared record link itself",
  "components/views/CardView.tsx":
    "a card is a list row: it opens through the list's own open() with the list's trail",
  "components/views/ListView.tsx":
    "a list row opens through the list's own open() with the list's trail",
  "components/views/ModelPage.tsx":
    "the page's own open, back and parent moves keep the trail themselves",
  "components/views/RecordPager.tsx":
    "next/previous record replaces the page inside the same trail",
  "components/views/AdoptDialog.tsx":
    "lands on the new environment once, when adopting finishes; not a clicked link",
  "components/views/CreateButton.tsx":
    "opens the new-record form, no record yet",
  "lib/use-open-create.ts": "opens the new-record form, no record yet",
};
// a path built from a value: `/x/${id}` as the `to` of a Link or of navigate
const BUILT = /(?:<Link[^>]*?\bto=\{|\bnavigate\(\{\s*to:\s*)`[^`]*\$\{/s;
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

it("builds no record link by hand outside the shared RecordLink", () => {
  const offenders = sources(root)
    .map((path) => ({
      name: relative(root, path).replaceAll("\\", "/"),
      text: readFileSync(path, "utf8"),
    }))
    .filter(({ name, text }) => !(name in ALLOWED) && BUILT.test(text))
    .map(({ name }) => name);
  expect(offenders).toEqual([]);
});
