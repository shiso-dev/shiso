import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { fields } from "./Fields";
import { ModuleDescription } from "./ModuleDescription";
import "./ModuleDescriptionField";

describe("ModuleDescription", () => {
  it("shows the page in a frame with a sandbox that allows no script", () => {
    render(
      <ModuleDescription
        url="/api/v1/modules/base/description/"
        label="Description"
      />,
    );
    const frame = screen.getByTitle("Description");
    expect(frame.tagName).toBe("IFRAME");
    expect(frame.getAttribute("sandbox")).toBe("allow-same-origin");
    expect(frame.getAttribute("src")).toBe("/api/v1/modules/base/description/");
  });

  it("is the field widget module_description", () => {
    expect(fields.get("module_description")).toBeDefined();
  });
});
