import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { fields } from "./Fields";

const Observed = fields.get("observed")!;
const looks = {
  ends_soon: { label: "Ends soon", tone: "warning", icon: "warning" },
};
const show = (value: Record<string, unknown>) =>
  render(
    <Observed
      value={value}
      record={{ id: 1 }}
      node={{ type: "field", key: "x", label: "X", looks }}
    />,
  );

it("says the value's own words in the look of its state, and when it was read", () => {
  const read = new Date(Date.now() - 3 * 3_600_000).toISOString();
  show({
    freshness: "ends_soon",
    label: "Valid until 12 March 2027",
    observed_at: read,
  });
  const words = screen.getByText(/Valid until 12 March 2027/);
  const shown = words.closest<HTMLElement>("[data-tone]")!;
  expect(shown.dataset.tone).toBe("warning");
  expect(shown.textContent).toContain("3 h ago");
  expect(screen.queryByText(/Ends soon/)).toBeNull();
});

it("says the word of the state when the value has none of its own", () => {
  show({ freshness: "ends_soon", observed_at: null });
  expect(screen.getByText("Ends soon")).toBeTruthy();
});

it("says a note of the value below it", () => {
  show({
    freshness: "ends_soon",
    label: "Valid until 5 January 2027",
    observed_at: new Date(Date.now() - 7 * 3_600_000).toISOString(),
    note: "Odoo last checked on 24 November 2026",
  });
  const shown = screen.getByText(/Valid until/).closest("[data-tone]")!;
  expect(shown.nextElementSibling?.textContent).toBe(
    "Odoo last checked on 24 November 2026",
  );
});
