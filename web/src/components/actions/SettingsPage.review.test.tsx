import { readFileSync } from "node:fs";
import { expect, it } from "vitest";

const page = readFileSync(
  "src/components/actions/SettingsPage.tsx",
  "utf8",
);
const shell = readFileSync("src/components/Shell.module.css", "utf8");

it("stays in view on a phone by the rule of a record's line", () => {
  expect(page).toContain("data-record-sheet");
  expect(shell).toContain(
    ".content:has([data-record-sheet]) .controlPanel:not([data-tall])",
  );
});
