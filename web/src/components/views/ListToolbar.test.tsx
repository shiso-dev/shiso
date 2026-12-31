import { afterEach, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import type { ViewNode } from "../../lib/view-types";
import { ListToolbar } from "./ListToolbar";

// as in router.tsx: the panel closing pops its own history entry, which nobody else hears
window.addEventListener("popstate", (event) => window.layerPop?.(event), true);

const change = vi.fn();
afterEach(() => change.mockClear());

const LIST: ViewNode = {
  type: "list",
  key: "environments",
  label: "Environments",
  search_options: [{ key: "name", label: "Name" }],
};
const LOGS: ViewNode = {
  ...LIST,
  search_options: [{ key: "regex", label: "Regular expression", in_box: true }],
};

// the address stays as it is: the answer to a search is still on its way
function mount(search: string, node = LIST, filtered = false) {
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <ListToolbar
          label="Environments"
          filters={
            filtered ? [{ type: "filter", key: "x", label: "Mine" }] : []
          }
          node={node}
          params={new URLSearchParams(search)}
          start={0}
          change={change}
          step={vi.fn()}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return {
    user: userEvent.setup(),
    box: screen.getByRole("combobox", {
      name: "Search this list",
    }) as HTMLInputElement,
  };
}
const tag = (words: string) =>
  screen.queryByRole("button", { name: `Remove filter: ${words}` });

it("shows a search of all fields from an old address as a tag, with an empty box", () => {
  const { box } = mount("search=staging");
  expect(tag("All fields: staging")).toBeTruthy();
  expect(box.value).toBe("");
});

it("makes a tag of each search at once, before its answer, and removes it again", async () => {
  const { user, box } = mount("");
  await user.type(box, "staging{Enter}");
  expect(tag("All fields: staging")).toBeTruthy();
  expect(box.value).toBe("");
  await user.type(box, "erp{Enter}");
  expect(change.mock.calls.at(-1)![0]).toMatchObject({
    search: "staging\nerp",
    search_field: undefined,
  });
  await user.type(box, "{Backspace}");
  expect(tag("All fields: erp")).toBeNull();
  expect(tag("All fields: staging")).toBeTruthy();
  fireEvent.click(tag("All fields: staging")!);
  expect(tag("All fields: staging")).toBeNull();
  expect(change.mock.calls.at(-1)![0].search).toBeUndefined();
});

it("keeps the word in the box where the search has no tags (the logs)", async () => {
  const { user, box } = mount("", LOGS);
  await user.type(box, "needle{Enter}");
  expect(box.value).toBe("needle");
  expect(tag("All fields: needle")).toBeNull();
});

it("types on in the box from a marked suggestion", async () => {
  const { user, box } = mount("");
  await user.type(box, "acme");
  await screen.findByRole("button", { name: /Search all fields for/ });
  for (const [key, value] of [
    ["x", "acmex"],
    // what Backspace and Delete then do is the browser's: the browser test holds it
    ["{Backspace}", "acmex"],
    ["{Delete}", "acmex"],
    [" ", "acmex "],
  ]) {
    await user.keyboard("{ArrowDown}");
    expect(document.activeElement).not.toBe(box);
    await user.keyboard(key);
    expect(document.activeElement).toBe(box);
    expect(box.value).toBe(value);
  }
  expect(change).not.toHaveBeenCalled();
});

it("takes one tag for each press while the answer is on its way", async () => {
  const { user, box } = mount(
    "search=acme%0Abeta%0Aerp&search_field=name,name,name",
  );
  await user.type(box, "{Backspace}{Backspace}");
  expect(tag("Name: acme")).toBeTruthy();
  expect(tag("Name: beta")).toBeNull();
  expect(tag("Name: erp")).toBeNull();
  expect(change.mock.calls.at(-1)![0].search).toBe("acme");
});

it("removes only the tag of the cross, also with a word in the box", async () => {
  const { user, box } = mount("search=acme%0Abeta");
  await user.type(box, "wo");
  fireEvent.click(tag("All fields: acme")!);
  expect(tag("All fields: beta")).toBeTruthy();
  expect(change.mock.calls.at(-1)![0].search).toBe("beta");
  expect(box.value).toBe("wo");
});

it("keeps a search on its way when another tag is removed", async () => {
  const { user, box } = mount("filter=x", LIST, true);
  await user.type(box, "acme{Enter}");
  fireEvent.click(screen.getByRole("button", { name: "Remove filter: Mine" }));
  expect(change.mock.calls.at(-1)![0]).toMatchObject({
    search: "acme",
    filter: undefined,
  });
});

it("drops the tag of a search that Back gave up before its answer", async () => {
  const { user, box } = mount("");
  await user.type(box, "acme{Enter}");
  window.history.replaceState({ __TSR_index: 1 }, ""); // a page's entry, not a layer's
  fireEvent.popState(window);
  expect(tag("All fields: acme")).toBeNull();
});
