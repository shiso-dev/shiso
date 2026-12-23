import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { MenuDropdown } from "./MenuDropdown";

const open = vi.hoisted(() => vi.fn());
vi.mock("../lib/open-action", () => ({ useOpenAction: () => open }));

async function choose(href: string) {
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, assign });
  open.mockClear();
  const user = userEvent.setup();
  render(
    <MenuDropdown
      label="Account menu"
      trigger={<>Account</>}
      items={[{ key: "target", label: "Target", href }]}
    />,
  );
  await user.click(screen.getByRole("button", { name: "Account menu" }));
  await user.click(await screen.findByRole("menuitem", { name: "Target" }));
  vi.unstubAllGlobals();
  return assign;
}

it.each([
  "/accounts/2fa/totp/activate/",
  "/api/v1/schema/",
  "/static/licences.txt",
  "/invite/example-not-a-token",
])(
  "an item whose href is the server path %s does a full page load, not a router move",
  async (href) => {
    const assign = await choose(href);
    expect(assign).toHaveBeenCalledWith(href);
    expect(open).not.toHaveBeenCalled();
  },
);

it("an item whose href is an app screen stays in the app", async () => {
  const assign = await choose("/preferences");
  expect(open).toHaveBeenCalledWith("/preferences");
  expect(assign).not.toHaveBeenCalled();
});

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
