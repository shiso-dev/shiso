import { expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import type { ViewNode } from "../../lib/view-types";
import { FieldValue } from "./Fields";

const node = {
  type: "field",
  key: "targets",
  field: "targets",
  label: "Applies to",
  widget: "reference",
} as ViewNode;
const targets = [
  { name: "Acme ERP / Production", production: true },
  { name: "Acme ERP / Staging", production: false },
];

it("marks production by a sign before the name, never by a badge beside it", () => {
  const { container } = render(
    <FieldValue node={node} record={{ id: 1, targets }} />,
  );
  const sign = screen.getByTitle("Production");
  expect(sign.querySelector("svg")).toBeTruthy();
  expect(sign.nextSibling?.textContent).toBe("Acme ERP / Production");
  expect(container.querySelector("[data-kind]")).toBeNull();
});
