import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { FieldValue } from "./Fields";
import type { ViewNode } from "../../lib/view-types";

vi.mock("./RecordLink", () => ({
  RecordLink: ({ to, label }: { to: string; label: string }) => (
    <a href={to}>{label}</a>
  ),
}));

const node = (extra: Partial<ViewNode>) =>
  ({ field: "value", label: "Value", ...extra }) as ViewNode;

describe("a field's text", () => {
  it("is the display field's where the node names one", () => {
    render(
      <FieldValue
        node={node({ display_field: "value_text" })}
        record={{ id: 1, value: 85, value_text: "85 %" }}
      />,
    );
    expect(screen.getByText("85 %")).toBeTruthy();
  });

  it("links a target with an href and reads one without as its name", () => {
    render(
      <FieldValue
        node={node({ widget: "reference" })}
        record={{
          id: 1,
          value: [
            { name: "Acme", href: "/clients/1" },
            { name: "999" },
            { type: "client" },
          ],
        }}
      />,
    );
    expect(screen.getByRole("link").getAttribute("href")).toBe("/clients/1");
    expect(screen.getAllByRole("link")).toHaveLength(1);
    expect(document.body.textContent).toBe("Acme, 999, Target");
  });
});
