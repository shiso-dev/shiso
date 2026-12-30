import { expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { isFiltered } from "../../lib/filtered";
import type { ViewNode } from "../../lib/view-types";
import { EmptyState } from "./EmptyState";
import { fields, FieldValue, Time } from "./Fields";

const node = (more: Partial<ViewNode> = {}): ViewNode => ({
  type: "field",
  key: "f",
  field: "f",
  label: "Steps",
  ...more,
});
const shown = (value: unknown, more: Partial<ViewNode> = {}) =>
  render(<FieldValue node={node(more)} record={{ id: 1, f: value }} />)
    .container.textContent;

it("shows a read-only choice as its label and an unknown value as itself", () => {
  const labels = { gave_up: "Gave up" };
  expect(shown("gave_up", { labels })).toBe("Gave up");
  expect(shown("brand_new", { labels })).toBe("brand_new");
});

it("draws a status from the look on its node", () => {
  const looks = { open: { label: "Open", tone: "danger", icon: "warning" } };
  const open = render(
    <FieldValue
      node={node({ widget: "status", looks })}
      record={{ id: 1, f: "open" }}
    />,
  );
  expect(open.container.querySelector("[data-tone=danger]")?.textContent).toBe(
    "Open",
  );
});

it.each([
  [2 * 60, "in 2 h"],
  [3 * 1440, "in 3 days"],
  [5, "in 5 min"],
  [-2 * 60, "2 h ago"],
  [0, "Just now"],
])("reads a time %s minutes away", (minutes, expected) => {
  render(
    <Time value={new Date(Date.now() + minutes * 60_000).toISOString()} />,
  );
  expect(screen.getByText(expected)).toBeTruthy();
});

it("shows the exact local time beside a planned one on a form", () => {
  const at = new Date(Date.now() + 18 * 60 * 60_000);
  const exact = at.toLocaleString("en-GB", {
    dateStyle: "medium",
    timeStyle: "short",
  });
  expect(
    render(<Time value={at.toISOString()} detail />).container.textContent,
  ).toBe(`in 18 h (${exact})`);
});

it.each([
  [false, {}, "No alert rules yet."],
  [true, {}, "No alert rules match these filters."],
  [false, { items: "messages" }, "No messages yet."],
])("writes the empty sentence (filtered %s)", (match, more, sentence) => {
  render(<EmptyState match={match} list={{ label: "Alert rules", ...more }} />);
  expect(screen.getByText(sentence)).toBeTruthy();
});

it("names an empty history and an empty read-only table", () => {
  expect(shown([], { widget: "timeline" })).toBe("No steps yet.");
  expect(
    shown([], {
      widget: "line_table",
      label: "People",
      columns: [
        {
          name: "name",
          label: "Name",
          input: { type: "text", required: false },
        },
      ],
    }),
  ).toContain("No people yet.");
});

it("draws an object as rows, not as JSON", () => {
  const text = shown(
    {
      number: 2,
      digest: "abc",
      content: { targets: [{ type: "host", id: 7 }] },
    },
    { widget: "detail_rows" },
  );
  expect(text).toBe("Number2Digestabc" + "ContentTargetsServer, ID 7");
  expect(fields.names()).not.toContain("json");
});

it("says None for an object without anything to show", () => {
  expect(shown({}, { widget: "detail_rows" })).toBe("None");
  const plan = { widget: "detail_rows", hide: "id" };
  expect(shown({ id: 7 }, plan)).toBe("None");
});

it("keeps a plan's digest and ids out of the plan only", () => {
  const value = { digest: "abc", content: { id: 7, type: "host" } };
  render(
    <FieldValue
      node={node({
        widget: "detail_rows",
        field: "latest_plan",
        hide: "digest,id",
      })}
      record={{ id: 1, latest_plan: value }}
    />,
  );
  expect(document.body.textContent).toBe("ContentTypehost");
});

it.each([
  ["view=card", false],
  ["view=card&page_size=20&ordering=name&group_by=kind", false],
  ["search=x", true],
  ["filter=production", true],
  ["host=5", true],
])("says whether %s hides rows", (address, hides) => {
  expect(isFiltered(new URLSearchParams(address), [{ key: "host" }])).toBe(
    hides,
  );
});

it("keeps no status word, colour or icon map in the browser", () => {
  const sources = import.meta.glob("../../**/*.tsx", {
    query: "?raw",
    import: "default",
    eager: true,
  }) as Record<string, string>;
  const maps = /^(const|let) (words|icons|tones|STATUS_WORDS|LAYER_WORDS)\b/m;
  expect(
    Object.keys(sources).filter(
      (file) => !file.includes(".test.") && maps.test(sources[file]),
    ),
  ).toEqual([]);
});
