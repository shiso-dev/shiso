import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { MenuDropdown } from "./MenuDropdown";

vi.mock("../lib/open-action", () => ({ useOpenAction: () => vi.fn() }));

const setup = { key: "monitoring.menu_configuration", label: "Configuration" };

it("draws a heading's items as one titled group the arrow keys pass through", async () => {
  const user = userEvent.setup();
  render(
    <MenuDropdown
      label="Incidents"
      trigger="Incidents"
      items={[
        { key: "incidents", label: "Incidents", href: "/incidents" },
        { key: "log", label: "Delivery log", href: "/delivery-log" },
        { key: "rules", label: "Rules", href: "/alert-rules", section: setup },
        {
          key: "channels",
          label: "Channels",
          href: "/channels",
          section: setup,
        },
      ]}
    />,
  );
  await user.tab();
  await user.keyboard("{Enter}");
  const group = await screen.findByRole("group", { name: "Configuration" });
  expect(
    within(group)
      .getAllByRole("menuitem")
      .map((item) => item.textContent),
  ).toEqual(["Rules", "Channels"]);
  expect(screen.getAllByRole("menuitem")).toHaveLength(4);
  expect(screen.queryByRole("menuitem", { name: "Configuration" })).toBeNull();
  const focused = (name: string) =>
    waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("menuitem", { name }),
      ),
    );
  await focused("Incidents");
  await user.keyboard("{ArrowDown}");
  await focused("Delivery log");
  await user.keyboard("{ArrowDown}");
  await focused("Rules");
});
