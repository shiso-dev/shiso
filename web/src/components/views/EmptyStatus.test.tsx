import { expect, it } from "vitest";
import { render } from "@testing-library/react";
import { FieldValue } from "./Fields";

it("draws no badge for a computed status that has nothing to say", () => {
  const node = { key: "health", field: "health", widget: "status" };
  const { container } = render(
    <FieldValue
      node={node as never}
      record={{ id: 1, health: "", health_look: null }}
    />,
  );
  expect(container.textContent).toBe("");
  expect(container.querySelector("svg")).toBeNull();
});
