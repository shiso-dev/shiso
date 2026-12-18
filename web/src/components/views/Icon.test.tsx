import { render } from "@testing-library/react";
import { expect, it } from "vitest";
import { KIND_ICONS, STAGE_ICONS } from "../../lib/icon-names";
import { Icon } from "./Icon";

const drawn = (name: string) =>
  render(<Icon name={name} />).container.querySelector("svg")!;

it("draws every stage and kind icon the server declarations name", () => {
  for (const name of [
    ...Object.values(STAGE_ICONS),
    ...Object.values(KIND_ICONS),
  ]) {
    const svg = drawn(name);
    expect(svg.getAttribute("class"), name).toContain(`lucide-${name}`);
  }
});

it("keeps the contract names", () => {
  expect(STAGE_ICONS).toEqual({
    production: "globe",
    staging: "flask-conical",
    development: "code-xml",
  });
  expect(KIND_ICONS).toEqual({
    runtime: "box",
    postgres_server: "cylinder",
    route: "network",
    found: "radar",
    database: "database",
    filestore: "folder",
  });
});

it("draws Revoke with shield-off, 16px at stroke 1.75, hidden from assistive technology", () => {
  const svg = drawn("shield-off");
  expect(svg.getAttribute("class")).toContain("lucide-shield-off");
  expect(svg.getAttribute("width")).toBe("16");
  expect(svg.getAttribute("stroke-width")).toBe("1.75");
  expect(svg.getAttribute("aria-hidden")).toBe("true");
});

it("maps the older renderer names onto Lucide glyphs and never draws nothing", () => {
  expect(drawn("cross").getAttribute("class")).toContain("lucide-x");
  expect(drawn("caret").getAttribute("class")).toContain("lucide-chevron-down");
  expect(drawn("no-such-icon").getAttribute("class")).toContain(
    "lucide-circle-question-mark",
  );
});
