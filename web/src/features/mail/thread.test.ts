// @vitest-environment node
// the real URL class, not the slow stand-in of the simulated page
import { expect, it } from "vitest";
import { linked } from "./thread";

const MOST = 65_536; // characters, the longest text the server takes
const fill = (piece: string) => piece.repeat(MOST).slice(0, MOST);

it.each([
  ["brackets in an address", `https://a/${")".repeat(MOST - 11)}x`],
  ["brackets after an address", `https://a/${")".repeat(MOST - 10)}`],
  ["every mark that ends a sentence", `https://a/${fill(".,;:!?)]")}`],
  ["marks and letters in turn", `https://a/${fill("))))))))x")}`],
  ["marks without an address", fill(")")],
  ["an address of marks alone", `https://${fill(")")}`],
  ["many short addresses", fill("https://a/)))x ")],
  ["addresses without a space between", fill("https://a/)))")],
  ["starts of an address", fill("https://")],
  ["starts of an address with a space", fill("https:// ")],
])("finds the addresses in a long text fast: %s", (_, long) => {
  const text = long.slice(0, MOST);
  const times = [1, 2, 3].map(() => {
    const start = performance.now();
    expect(
      linked(text)
        .map((piece) => piece.text)
        .join(""),
    ).toBe(text);
    return performance.now() - start;
  });
  expect(Math.min(...times)).toBeLessThan(50); // the best of three: others use the computer too
});

it.each([
  ["see https://a.org/x.", "https://a.org/x"],
  ["(https://a.org/x)?!", "https://a.org/x"],
  ["https://a.org/a.b,c)d", "https://a.org/a.b,c)d"],
  ["https://a.org/?q=1, more", "https://a.org/?q=1"],
  ["HTTP://A.org", "HTTP://A.org"],
  ["https://.", undefined],
  ["https://)))", undefined],
  ["javascript:alert(1)", undefined],
])("ends an address where the sentence goes on: %s", (text, href) => {
  expect(linked(text).find((piece) => piece.href)?.href).toBe(href);
});
