import { afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import type { ViewMetadata } from "../../lib/view-types";
import { ListHeader } from "./ListHeader";

// The sentence about who may add never takes the place of the list's name or gear.
const host = { current: null as HTMLElement | null };
const frame = { folded: false };
vi.mock("../PageFrame", () => ({
  useIsFolded: () => frame.folded,
  useRecordFrameHost: () => host.current,
}));
vi.mock("./ListActions", () => ({ ListActions: () => <button>Gear</button> }));
afterEach(() => host.current?.remove());

const REASON =
  "Only people with the permission Add clients and projects can add one.";
function mount(folded: boolean) {
  frame.folded = folded;
  host.current = document.body.appendChild(document.createElement("div"));
  return render(
    <ListHeader
      config={{ model: "tenancy.Client" } as never}
      metadata={
        {
          create: { allowed: false, quiet: true, reason: REASON },
        } as unknown as ViewMetadata
      }
      label="Clients"
      params={new URLSearchParams()}
    />,
  );
}

it("keeps the name and gear in their row, the sentence below it", () => {
  mount(false);
  const row = screen.getByRole("heading", { name: "Clients" }).parentElement!;
  expect(row.textContent).toBe("ClientsGear");
  expect(screen.getByText(REASON).parentElement).toBe(row.parentElement);
});

it("leaves it out of the page frame's row of buttons", () => {
  const { container } = mount(true);
  expect(host.current!.textContent).not.toContain(REASON);
  expect(container.textContent).toBe(REASON);
});
