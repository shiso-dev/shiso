// @vitest-environment node
import { readFileSync } from "node:fs";
import { expect, test } from "vitest";
import { otherLanguages } from "../../vite.config";

test.each([
  "react-aria/dist/private/table",
  "react-aria-components/dist/private",
])("of %s's languages only en-US is built", (folder) => {
  const source = readFileSync(`node_modules/${folder}/intlStrings.mjs`, "utf8");
  const imports = [...source.matchAll(/from "(\.[^"]*\/intl\/[^"]*)"/g)].map(
    (m) => m[1],
  );
  expect(imports.length).toBeGreaterThan(30);
  expect(imports.filter((i) => !otherLanguages.test(i))).toEqual([
    expect.stringContaining("en-US"),
  ]);
});
