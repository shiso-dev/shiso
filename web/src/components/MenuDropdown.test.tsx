import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { MenuDropdown } from "./MenuDropdown";

vi.mock("../lib/open-action", () => ({ useOpenAction: () => vi.fn() }));

it.each([true, false])(
  "keyboard menu starts on current item, otherwise first (%s)",
  async (current) => {
    const user = userEvent.setup();
    render(
      <MenuDropdown
        label="More areas"
        trigger="More"
        items={[
          { key: "resources", label: "Resources", href: "/resources" },
          {
            key: "discovery",
            label: "Discovery review",
            href: "/discovery",
            current,
          },
        ]}
      />,
    );
    await user.tab();
    await user.keyboard("{Enter}");
    expect(
      await screen.findByRole("menu", { name: "More areas" }),
    ).toBeTruthy();
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("menuitem", {
          name: current ? "Discovery review" : "Resources",
        }),
      ),
    );
    await user.keyboard("{Escape}");
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("button", { name: "More" }),
      ),
    );
  },
);

it("pointer opening gives no item visible focus", async () => {
  const user = userEvent.setup();
  render(
    <MenuDropdown
      label="Account menu"
      trigger={<>Account</>}
      header={
        <>
          <strong>Sam Operator</strong>
          <small>Administrator</small>
        </>
      }
      items={[
        {
          key: "preferences",
          label: "Preferences",
          href: "/preferences",
          current: true,
        },
        { key: "settings", label: "Settings", href: "/settings" },
      ]}
    />,
  );
  await user.click(screen.getByRole("button", { name: "Account menu" }));
  await screen.findByRole("menu", { name: "Account menu" });
  for (const item of screen.getAllByRole("menuitem"))
    expect(item.hasAttribute("data-focus-visible")).toBe(false);
  expect(
    screen
      .getByRole("menuitem", { name: "Preferences" })
      .getAttribute("aria-current"),
  ).toBe("page");
});
