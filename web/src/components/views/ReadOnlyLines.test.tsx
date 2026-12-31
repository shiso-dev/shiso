import { expect, it } from "vitest";
import { render } from "@testing-library/react";
import { FieldValue } from "./Fields";

const column = (name: string, more: object = {}) => ({
  name,
  label: name,
  input: { type: "text" as const, required: false },
  ...more,
});
const table = (columns: ReturnType<typeof column>[], row: object) =>
  render(
    <FieldValue
      node={{
        type: "field",
        key: "f",
        field: "f",
        label: "Rows",
        widget: "line_table",
        columns,
      }}
      record={{ id: 1, f: [row] }}
    />,
  ).container;

it("draws a cell as a badge when its row brings the look for it", () => {
  const look = { tone: "danger", icon: "cross" };
  const found = table([column("effect")], {
    effect: "Stops a deploy",
    effect_look: look,
  });
  const badge = found.querySelector("td [data-tone=danger]");
  expect(badge?.textContent).toBe("Stops a deploy");
  expect(badge?.querySelector("svg")).toBeTruthy();
});

it("shares the width by the weights of the columns, and only then", () => {
  const row = { a: "x", b: "y" };
  const weighed = table([column("a", { weight: 3 }), column("b")], row);
  const widths = [...weighed.querySelectorAll("col")].map(
    (one) => one.style.width,
  );
  expect(widths).toEqual(["75%", "25%"]);
  expect(
    table([column("a"), column("b")], row).querySelector("col"),
  ).toBeNull();
});
