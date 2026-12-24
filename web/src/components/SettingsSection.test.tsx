import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { expect, it } from "vitest";
import { App } from "../App";
import { startData } from "../test-data";
import { makeRouter } from "../router";

const alerts = { key: "alerts", label: "Alerts" };
const page = (key: string, label: string, extra: object = {}) => ({
  key,
  label,
  route: `/${key}`,
  action: {
    type: "window" as const,
    model: `m.${key}`,
    views: ["list"],
    parameters: {},
  },
  ...extra,
});
const four = [
  page("access", "People and access", { icon: "users" }),
  page("roles", "Roles", { section: alerts }),
  page("hosts", "Servers", { section: alerts }),
  page("operations", "Operations"),
];

function mount(path: string, items = four) {
  const history = createMemoryHistory({ initialEntries: [path] });
  const router = makeRouter(history);
  const data = {
    ...startData,
    navigation: {
      ...startData.navigation,
      apps: [{ key: "base.menu_settings", label: "Settings", items }],
    },
  };
  render(<App startData={data} router={router} />);
  return { history, router };
}
const tab = (name: string) => screen.findByRole("tab", { name });
const selected = async (name: string) =>
  expect((await tab(name)).getAttribute("aria-selected")).toBe("true");

it("moves through the names with the arrows and opens one with Enter", async () => {
  const user = userEvent.setup();
  const { history, router } = mount("/access");
  await selected("People and access");
  act(() => screen.getByRole("tab", { name: "People and access" }).focus());
  await user.keyboard("{ArrowDown}{ArrowDown}");
  expect(document.activeElement).toBe(await tab("Servers"));
  expect(history.location.pathname).toBe("/access");
  await user.keyboard("{Enter}");
  await waitFor(() => expect(history.location.pathname).toBe("/hosts"));
  await selected("Servers");
  await act(() => router.navigate({ to: "/settings" }));
  await waitFor(() => expect(history.location.pathname).toBe("/access"));
  act(() => history.back());
  await waitFor(() => expect(history.location.pathname).toBe("/hosts"));
});

it("opens a page once with a click", async () => {
  const { history } = mount("/access");
  const before = history.length;
  await userEvent.click(await tab("Roles"));
  await selected("Roles");
  expect(history.location.pathname).toBe("/roles");
  expect(history.length).toBe(before + 1);
});

it("draws an icon for each name and a heading that is no entry", async () => {
  mount("/access");
  const list = await screen.findByRole("tablist", { name: "Settings" });
  expect(
    within(list)
      .getAllByRole("tab")
      .map((each) => [
        each.querySelector("[title]")!.textContent,
        each.querySelector("svg")!.classList.contains("lucide-package"),
      ]),
  ).toEqual([
    ["People and access", false],
    ["Roles", true],
    ["Servers", true],
    ["Operations", true],
  ]);
  const heading = within(list).getByText("Alerts");
  // drawn above the first of its names, and no part of that name
  expect(heading.closest("[role=tab]")).toBe(await tab("Roles"));
  for (const name of ["Roles", "Servers"])
    expect((await tab(name)).getAttribute("aria-describedby")).toBe(heading.id);
  expect((await tab("Operations")).hasAttribute("aria-describedby")).toBe(
    false,
  );
});

it("has a button for a narrow window that does not repeat the page's name", async () => {
  mount("/roles");
  await selected("Roles");
  const button = screen.getByRole("button", { name: "Settings pages" });
  expect(button.textContent).toBe("Settings pages");
  await userEvent.click(button);
  expect(
    screen.getAllByRole("menuitem").map((each) => each.textContent),
  ).toEqual(four.map((each) => each.label));
});

it("draws a heading with one name as that name, as the header does", async () => {
  mount("/access", [four[0], four[1]]);
  const list = await screen.findByRole("tablist", { name: "Settings" });
  expect(within(list).queryByText("Alerts")).toBeNull();
});

it("asks a page that holds unsaved changes, and stays on it when told to", async () => {
  const { history } = mount("/access");
  let asked = 0;
  const release = history.block({
    blockerFn: () => {
      asked += 1;
      return true;
    },
    enableBeforeUnload: false,
  });
  await userEvent.click(await tab("Roles"));
  await waitFor(() => expect(asked).toBe(1));
  expect(history.location.pathname).toBe("/access");
  await selected("People and access");
  release();
});
