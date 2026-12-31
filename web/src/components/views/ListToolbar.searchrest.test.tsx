import { afterEach, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import type { ListPage, ViewNode } from "../../lib/view-types";
import { ListToolbar } from "./ListToolbar";
import { getNotifications } from "../../lib/notifications";

window.addEventListener("popstate", (event) => window.layerPop?.(event), true);

const change = vi.fn();
const step = vi.fn();
afterEach(() => {
  change.mockClear();
  step.mockClear();
});

const LIST: ViewNode = {
  type: "list",
  key: "environments",
  label: "Environments",
  search_options: [
    { key: "name", label: "Name" },
    { key: "client__name", label: "Client" },
  ],
};
const FILTERS: ViewNode[] = [{ type: "filter", key: "mine", label: "Mine" }];
const PAGE: ListPage = {
  count: 60,
  next: "/api/v1/models/x/?cursor=a",
  previous: null,
  results: [{ id: 1 }],
};

// the address stays as it is: the answer is still on its way
function mount(search: string) {
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <ListToolbar
          label="Environments"
          filters={FILTERS}
          node={LIST}
          params={new URLSearchParams(search)}
          page={PAGE}
          start={0}
          change={change}
          step={step}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return {
    user: userEvent.setup(),
    box: screen.getByRole("combobox", { name: "Search this list" }),
  };
}
const cross = (words: string) =>
  screen.getByRole("button", { name: `Remove filter: ${words}` });
const tags = () =>
  screen
    .queryAllByRole("button", { name: /^Remove / })
    .map((button) => button.getAttribute("aria-label"));

// one tag each: all fields, the name, the client
const THREE = "search=a%0Ab%0Ac&search_field=%2Cname%2Cclient__name";

it.each(["{Enter}", " "])(
  "moves the focus to the next cross, the one before, then the field (%s)",
  async (key) => {
    const { user, box } = mount(THREE);
    cross("Name: b").focus();
    await user.keyboard(key);
    expect(document.activeElement).toBe(cross("Client: c"));
    await user.keyboard(key);
    expect(document.activeElement).toBe(cross("All fields: a"));
    await user.keyboard(key);
    expect(document.activeElement).toBe(box);
  },
);

it("shows an applied favourite as one tag, and its cross clears all of it", async () => {
  const holds = JSON.stringify({ search: "a", filter: "mine" });
  const { user } = mount(
    `search=a%0Ab&search_field=%2C%7E1&filter=mine&favorite=My+work&favorite_holds=${encodeURIComponent(holds)}`,
  );
  expect(tags()).toEqual(["Remove My work", "Remove filter: All fields: b"]);
  await user.click(screen.getByRole("button", { name: "Remove My work" }));
  expect(change.mock.calls.at(-1)![0]).toMatchObject({
    search: "b",
    filter: undefined,
    favorite: undefined,
    favorite_holds: undefined,
  });
  expect(tags()).toEqual(["Remove filter: All fields: b"]);
});

it("keeps the favourite when something is added after it", async () => {
  const holds = JSON.stringify({ filter: "mine" });
  const { user, box } = mount(
    `filter=mine&favorite=Own&favorite_holds=${encodeURIComponent(holds)}`,
  );
  await user.type(box, "x{Enter}");
  expect(tags()).toEqual(["Remove Own", "Remove filter: All fields: x"]);
});

it("shows the parts again once the favourite is no longer whole", () => {
  const holds = JSON.stringify({ search: "a\nb" });
  mount(`search=a&favorite=Old&favorite_holds=${encodeURIComponent(holds)}`);
  expect(tags()).toEqual(["Remove filter: All fields: a"]);
});

it("removes two tags with a quick double Backspace, a filter too", () => {
  const { box } = mount("search=a&filter=mine");
  fireEvent.keyDown(box, { key: "Backspace" });
  fireEvent.keyDown(box, { key: "Backspace" });
  expect(tags()).toEqual([]);
  expect(change.mock.calls.at(-1)![0]).toMatchObject({
    filter: undefined,
    search: undefined,
  });
});

it("does not let Next page drop a search that still loads", async () => {
  const { user, box } = mount("");
  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(step).toHaveBeenCalledTimes(1);
  await user.type(box, "x{Enter}");
  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(step).toHaveBeenCalledTimes(1);
});

it("leaves out a search field the list does not know, and says so", () => {
  mount("search=a%0Ab&search_field=nothing%2Cname");
  expect(change).toHaveBeenCalledExactlyOnceWith(
    { search: "b", search_field: "name" },
    true,
  );
  expect(getNotifications().items.map((toast) => toast.message)).toContain(
    "This list cannot be searched by “nothing”, so that search was left out.",
  );
});

it("shows the words of one field in one tag, joined by or, and removes them together", async () => {
  const { user } = mount(
    "search=a%0Ab%0Ac&search_field=name%2Cclient__name%2Cname",
  );
  expect(tags()).toEqual([
    "Remove filter: Name: a or c",
    "Remove filter: Client: b",
  ]);
  await user.click(cross("Name: a or c"));
  expect(change.mock.calls.at(-1)![0]).toMatchObject({
    search: "b",
    search_field: "client__name",
  });
});

it("gives a word added to a favourite's field its own key, so that it narrows", async () => {
  const holds = JSON.stringify({ search: "a", search_field: "name" });
  const { user, box } = mount(
    `search=a&search_field=name&favorite=Own&favorite_holds=${encodeURIComponent(holds)}`,
  );
  await user.type(box, "x");
  await user.click(
    await screen.findByRole("button", { name: "Search name for: x" }),
  );
  expect(change.mock.calls.at(-1)![0]).toMatchObject({
    search: "a\nx",
    search_field: "name,name~1",
  });
  expect(tags()).toEqual(["Remove Own", "Remove filter: Name: x"]);
  // without the favourite the added words are the field's own again
  await user.click(screen.getByRole("button", { name: "Remove Own" }));
  expect(change.mock.calls.at(-1)![0]).toMatchObject({
    search: "x",
    search_field: "name",
  });
});
