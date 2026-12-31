import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, it } from "vitest";

/** A focused button always shows its ring: the ring's shadow is `!important`, so no rule of a
 * disabled, loading, done or hovered button can take it away, unless it is `!important` too. */
const css = readFileSync(
  join(process.cwd(), "src/components/views/Views.module.css"),
  "utf8",
).replace(/\/\*[\s\S]*?\*\//g, "");
const rules = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
  .map(([, selector, body]) => ({ selector: selector.trim(), body }))
  .filter(({ selector }) =>
    /\.(button|iconButton|textButton)\b/.test(selector),
  );

it("no rule for a button beats the focus ring", () => {
  const forced = rules.filter(({ body }) =>
    /box-shadow:[^;]*!important/.test(body),
  );
  expect(forced.map(({ selector }) => selector)).toEqual([
    ":is(.button, .iconButton, .textButton):focus-visible",
    // inside, for the pager's arrows, whose group cuts off what is outside
    ".pagerArrows .iconButton:focus-visible",
    // the arrow in the search box: its ring is drawn inside the field, by its tile
    ".searchBox > .iconButton:focus-visible",
  ]);
  const tile = rules.filter(
    ({ selector }) =>
      selector === ".searchBox > .iconButton:focus-visible::before",
  );
  for (const { body } of [...forced.slice(0, 2), ...tile])
    expect(body).toContain("var(--ring)");
  expect(tile).toHaveLength(1);
});

/** A dimmed button with the focus is washed from above, not made see-through: its ring stays. */
it("a focused dimmed button is as dimmed as without the focus, under a full ring", () => {
  const focused = rules.filter(
    ({ selector }) =>
      selector.includes('[aria-disabled="true"]') &&
      selector.includes(":focus-visible"),
  );
  const own = focused.map(({ body }) => body).join("");
  expect(own.match(/opacity:[^;]*/g)).toEqual(["opacity: 1"]);
  expect(own).toContain("calc(100% - var(--opacity-disabled) * 100%)");
  // the pager's ring is inside the button: its rule must be as strong as the wash's, to beat it
  expect(css).toMatch(
    /\.pagerArrows \.iconButton\[aria-disabled="true"\]:focus-visible::after \{\s*inset: var\(--ring-width\)/,
  );
});

const tokens = readFileSync(
  join(process.cwd(), "src/tokens/tokens.css"),
  "utf8",
).replace(/\/\*[\s\S]*?\*\//g, "");
const dark = tokens.indexOf(':root[data-theme="dark"]');
const rgb = (hex: string) =>
  [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16));
const light = (colour: number[]) =>
  colour
    .map((part) => part / 255)
    .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
    .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
/** what a button stands on: cards, the page, dialogs, rows, and the tinted lines */
const grounds = [
  "surface",
  "surface-subtle",
  "surface-sunken",
  "surface-raised",
  "surface-hover",
  "surface-selected",
  "accent-subtle",
  "status-success-bg",
  "status-warning-bg",
  "status-danger-bg",
];

it.each([
  ["light", tokens.slice(0, dark)],
  ["dark", tokens.slice(dark)],
])("the ring has 3 to 1 against every ground, %s", (_theme, css) => {
  const value = (name: string) =>
    css.match(new RegExp(`--${name}: ([^;]+);`))![1];
  const ring = value("ring")
    .match(/[\d.]+/g)!
    .map(Number);
  expect(ring.slice(0, 3)).toEqual(rgb(value("accent")));
  for (const name of grounds) {
    const hex = value(name).startsWith("#") ? value(name) : value("accent");
    const ground = rgb(hex);
    const seen = ground.map((g, i) => ring[i] * ring[3] + g * (1 - ring[3]));
    const [high, low] = [light(seen), light(ground)].sort((a, b) => b - a);
    expect((high + 0.05) / (low + 0.05), name).toBeGreaterThanOrEqual(3);
  }
});
