import { expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { FieldValue } from "./Fields";

const PATHS = ["/opt/old", "/opt/keep", "/opt/new"];
const part = (text: string, change: string) => ({ text, change });
const columns = ["what", "file", "before", "after"].map((name) => ({
  name,
  label: name,
  input: { type: "text" as const, required: false },
}));

/** What stands with this path alone: the path, its sign and the word for screen readers. */
function around(container: HTMLElement, path: string) {
  return [...container.querySelectorAll("*")]
    .map((element) => element.textContent ?? "")
    .filter((text) => text.includes(path))
    .filter((text) => !PATHS.some((o) => o !== path && text.includes(o)))
    .join(" | ");
}

it("shows each part of a cell with a sign and a word for what changes", () => {
  const value = [
    {
      what: "Add-ons path",
      file: "/etc/odoo.conf",
      before: [part("/opt/old", "dropped"), part("/opt/keep", "unchanged")],
      after: [part("/opt/keep", "unchanged"), part("/opt/new", "added")],
    },
  ];
  const { container } = render(
    <FieldValue
      node={{
        type: "field",
        key: "f",
        field: "f",
        label: "Plan",
        widget: "line_table",
        columns,
      }}
      record={{ id: 1, f: value }}
    />,
  );
  expect(around(container, "/opt/new")).toMatch(/\+/);
  expect(around(container, "/opt/new")).toMatch(/added/i);
  expect(around(container, "/opt/old")).toMatch(/[-−]/);
  expect(around(container, "/opt/old")).toMatch(/dropped|removed/i);
  expect(around(container, "/opt/keep")).toContain("/opt/keep");
  expect(around(container, "/opt/keep")).not.toMatch(/\+|added|dropped/i);
});

it("explains the table behind the help icon", () => {
  render(
    <FieldValue
      node={{
        type: "field",
        key: "f",
        field: "f",
        label: "Plan",
        widget: "line_table",
        help: "What the run changes on the server.",
        columns,
      }}
      record={{ id: 1, f: [] }}
    />,
  );
  expect(screen.getByRole("button", { name: "Help: Plan" })).toBeTruthy();
});
