import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import axe from "axe-core";
import ReferencePicker from "./ReferencePicker";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";

const VIEWS = {
  hash: "v1",
  list: {
    type: "list",
    key: "clients",
    label: "Clients",
    children: [
      { type: "field", key: "name", field: "name", label: "Name" },
      { type: "field", key: "slug", field: "slug", label: "Short name" },
    ],
  },
};
vi.mock("@tanstack/react-router", async (original) => ({
  ...(await original<object>()),
  Link: ({
    to,
    children,
    onClick,
  }: {
    to: string;
    children: unknown;
    onClick: React.MouseEventHandler;
  }) => (
    <a href={to} onClick={onClick}>
      {children as never}
    </a>
  ),
}));
let requests: URL[];
let results: { id: number; name: string; slug?: string }[];
let selected: unknown;
let fail: boolean;
beforeEach(() => {
  requests = [];
  selected = undefined;
  fail = false;
  results = [{ id: 37, name: "Permitted client", slug: "permitted" }];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input.toString());
      if (url.pathname.startsWith("/api/v1/views/"))
        return new Response(JSON.stringify(VIEWS));
      requests.push(url);
      return fail
        ? new Response("Failure", { status: 503 })
        : new Response(
            JSON.stringify({
              count: results.length,
              next: null,
              previous: null,
              results,
            }),
          );
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());
function mount(initialValue: unknown = null, initialLabel = "") {
  function Harness() {
    const [value, setValue] = useState(initialValue);
    return (
      <main>
        <label htmlFor="client-picker">Client</label>
        <ReferencePicker
          id="client-picker"
          label="Client"
          endpoint="/api/v1/models/tenancy.client/"
          value={value}
          initialLabel={initialLabel}
          onChange={(next) => {
            selected = next;
            setValue(next);
          }}
        />
      </main>
    );
  }
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return {
    ...render(
      <ServicesContext.Provider value={createServices(startData)}>
        <QueryClientProvider client={client}>
          <Harness />
        </QueryClientProvider>
      </ServicesContext.Provider>,
    ),
    user: userEvent.setup(),
  };
}
const names = () =>
  screen.getAllByRole("option").map((option) => option.textContent);

/** The dialog is loaded on demand and focuses its search box as it draws: that belongs in `act`. */
async function searchMore(user: ReturnType<typeof userEvent.setup>) {
  const option = await screen.findByRole("option", { name: "Search more…" });
  await act(async () => {
    await user.click(option);
    await vi.dynamicImportSettled();
  });
  return screen.findByRole("dialog", { name: "Search: Client" });
}

const value = (input: HTMLElement) => (input as HTMLInputElement).value;
/** The words stay where they are and the field says why nothing was taken. */
async function unchosen(input: HTMLElement, words: string) {
  expect(await screen.findByText("Choose one from the list.")).toBeTruthy();
  expect(input.getAttribute("aria-invalid")).toBe("true");
  expect(value(input)).toBe(words);
}

it("shows the first choices on a click, before anything is typed", async () => {
  const { user } = mount();
  const input = screen.getByRole("combobox", { name: "Client" });
  expect(requests).toEqual([]); // nothing is read for a field nobody opens
  await user.click(input);
  await screen.findByRole("option", { name: "Permitted client" });
  expect(names()).toEqual(["Permitted client", "Search more…"]);
  expect(requests).toHaveLength(1);
  expect(requests[0]?.pathname).toBe("/api/v1/models/tenancy.client/");
  expect(Object.fromEntries(requests[0]!.searchParams)).toEqual({
    ordering: "name",
    page_size: "7",
  });
  await user.click(screen.getByRole("option", { name: "Permitted client" }));
  await waitFor(() => expect(selected).toBe("37"));
  expect((input as HTMLInputElement).value).toBe("Permitted client");
});
it("narrows the choices from the first character", async () => {
  const { user } = mount();
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.type(input, "P");
  await waitFor(() =>
    expect(requests.at(-1)?.searchParams.get("search")).toBe("P"),
  );
  const option = await screen.findByRole("option", {
    name: "Permitted client",
  });
  // marked while typing, so Enter alone takes it
  await waitFor(() => expect(option.dataset.focused).toBe("true"));
  await user.keyboard("{Enter}");
  await waitFor(() => expect(selected).toBe("37"));
});
it("opens again on a click after Escape", async () => {
  const { user } = mount();
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.click(input);
  await screen.findByRole("option", { name: "Permitted client" });
  await user.keyboard("{Escape}");
  await waitFor(() => expect(screen.queryByRole("option")).toBeNull());
  await user.click(input);
  await screen.findByRole("option", { name: "Permitted client" });
});
it("offers the others beside a chosen record and keeps it when nothing is picked", async () => {
  results = [{ id: 1, name: "Another client" }];
  const { user } = mount(37, "Permitted client");
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.click(input);
  await screen.findByRole("option", { name: "Another client" });
  expect(requests[0]?.searchParams.has("search")).toBe(false);
  expect(names()).toEqual([
    "Permitted client",
    "Another client",
    "Search more…",
  ]);
  await user.tab();
  expect((input as HTMLInputElement).value).toBe("Permitted client");
  expect(selected).toBeUndefined();
});
it("says when there is nothing to choose", async () => {
  results = [];
  const { user } = mount();
  await user.click(screen.getByRole("combobox", { name: "Client" }));
  expect(await screen.findByText("No records")).toBeTruthy();
  expect(screen.queryByRole("option", { name: "Search more…" })).toBeNull();
});
it("says what matches nothing and still offers to search more", async () => {
  results = [];
  const { user } = mount(37, "Permitted client");
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.clear(input);
  await user.type(input, "zzzz");
  expect(await screen.findByText("No client matches zzzz")).toBeTruthy();
  expect(screen.getByRole("option", { name: "Search more…" })).toBeTruthy();
});
it("keeps the chosen record when what is typed matches nothing", async () => {
  results = [];
  const { user } = mount(37, "Permitted client");
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.type(input, "zzzz");
  await user.tab();
  await unchosen(input, "Permitted clientzzzz");
  expect(selected).toBeUndefined();
});
it("puts the chosen record's name back on Escape and stays closed", async () => {
  results = [];
  const { user } = mount(37, "Permitted client");
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.tripleClick(input); // typed over, as a person does
  await user.keyboard("zzzz");
  await screen.findByText("No client matches zzzz");
  await user.keyboard("{Escape}");
  await waitFor(() =>
    expect((input as HTMLInputElement).value).toBe("Permitted client"),
  );
  await new Promise((resolve) => window.setTimeout(resolve, 100));
  expect(input.getAttribute("aria-expanded")).toBe("false");
  expect(selected).toBeUndefined();
});
it("takes a name typed in full when the field is left by a click", async () => {
  const { user } = mount();
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.type(input, "permitted client");
  await user.click(document.body);
  await waitFor(() => expect(selected).toBe("37"));
  expect((input as HTMLInputElement).value).toBe("Permitted client");
});
it("takes the only match of a part of a name", async () => {
  const { user } = mount();
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.type(input, "Perm");
  await user.click(document.body);
  await waitFor(() => expect(selected).toBe("37"));
  expect(value(input)).toBe("Permitted client");
});
it("takes none of several on a click elsewhere, and Escape restores", async () => {
  results = [
    { id: 1, name: "Permitted one" },
    { id: 2, name: "Permitted two" },
  ];
  const { user } = mount(37, "Permitted client");
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.tripleClick(input);
  await user.keyboard("Permitted");
  await user.click(document.body);
  await unchosen(input, "Permitted");
  expect(selected).toBeUndefined();
  await user.click(input);
  await user.keyboard("{Escape}{Escape}");
  await waitFor(() => expect(value(input)).toBe("Permitted client"));
  expect(screen.queryByText("Choose one from the list.")).toBeNull();
  expect(selected).toBeUndefined();
});
it("searches more in a dialog with the model's own list", async () => {
  const { user } = mount();
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.type(input, "Per");
  const dialog = await searchMore(user);
  const search = within(dialog).getByRole("searchbox");
  expect((search as HTMLInputElement).value).toBe("Per");
  await within(dialog).findByText("permitted"); // a column the dropdown lacks
  await user.click(
    within(dialog).getByRole("link", { name: "Permitted client" }),
  );
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect(selected).toBe("37");
  expect((input as HTMLInputElement).value).toBe("Permitted client");
});
it("keeps the record when the dialog is closed without a choice", async () => {
  const { user } = mount(37, "Permitted client");
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.click(input);
  const dialog = await searchMore(user);
  await user.click(within(dialog).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  expect((input as HTMLInputElement).value).toBe("Permitted client");
  expect(selected).toBeUndefined();
});
it("keeps a supplied name without querying or exposing its id as the label", async () => {
  const { user, container } = mount(37, "Permitted client");
  const input = screen.getByRole("combobox", { name: "Client" });
  expect((input as HTMLInputElement).value).toBe("Permitted client");
  await new Promise((resolve) => window.setTimeout(resolve, 300));
  expect(requests).toEqual([]);
  expect((await axe.run(container)).violations).toEqual([]);
  await user.clear(input);
  await user.type(input, "Pe");
  await screen.findByRole("option", { name: "Permitted client" });
  await user.keyboard("{Escape}");
  await waitFor(() =>
    expect(input.getAttribute("aria-expanded")).toBe("false"),
  );
  expect(document.activeElement).toBe(input);
  expect(selected).toBe(37); // typed without a choice: the record that was there stays
});
it("shows a retryable server failure and never invents a choice", async () => {
  fail = true;
  const { user } = mount();
  await user.type(screen.getByRole("combobox", { name: "Client" }), "Pe");
  const retry = await screen.findByRole("button", { name: "Try again" });
  expect(screen.queryByRole("option", { name: "Permitted client" })).toBeNull();
  fail = false;
  await user.click(retry);
  await screen.findByRole("option", { name: "Permitted client" });
  await waitFor(() =>
    expect(screen.getByRole("status").textContent).toContain(
      "1 matching client",
    ),
  );
});
it("takes nothing when Enter is on Search more", async () => {
  // the step an earlier dialog left in the browser's history is taken back late, here
  await new Promise((resolve) => window.setTimeout(resolve, 100));
  const { user } = mount();
  await user.type(screen.getByRole("combobox", { name: "Client" }), "Per");
  const option = await screen.findByRole("option", {
    name: "Permitted client",
  });
  await waitFor(() => expect(option.dataset.focused).toBe("true"));
  await act(async () => {
    await user.keyboard("{ArrowDown}{Enter}");
    await vi.dynamicImportSettled();
  });
  const dialog = await screen.findByRole("dialog", { name: "Search: Client" });
  await new Promise((resolve) => window.setTimeout(resolve, 100));
  expect(selected).toBeUndefined();
  // closed here, so that its step in the browser's history does not reach the next test
  await user.click(within(dialog).getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
});
it("stays closed when a name is taken before its choices arrived", async () => {
  const { user } = mount();
  const input = screen.getByRole("combobox", { name: "Client" });
  const answer = vi.mocked(fetch).getMockImplementation()!;
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  vi.mocked(fetch).mockImplementation(async (...args) => {
    await held;
    return answer(...args);
  });
  await user.type(input, "Perm{Enter}");
  release();
  await waitFor(() => expect(selected).toBe("37"));
  await new Promise((resolve) => window.setTimeout(resolve, 100));
  expect((input as HTMLInputElement).value).toBe("Permitted client");
  expect(input.getAttribute("aria-expanded")).toBe("false");
});
it("puts the old record back when a cleared box was typed in again without a choice", async () => {
  results = [];
  const { user } = mount(37, "Permitted client");
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.clear(input);
  await user.type(input, "zzzz");
  await user.tab();
  await unchosen(input, "zzzz");
  expect(selected).toBe(37); // the stored record is not changed
});
it("saves a box that was cleared and left as empty", async () => {
  const { user } = mount(37, "Permitted client");
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.clear(input);
  await user.tab();
  await new Promise((resolve) => window.setTimeout(resolve, 100));
  expect((input as HTMLInputElement).value).toBe("");
  expect(selected).toBeNull();
});
it("takes no name that two records have", async () => {
  results = [
    { id: 1, name: "Twin" },
    { id: 2, name: "Twin" },
  ];
  const { user } = mount(37, "Permitted client");
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.tripleClick(input);
  await user.keyboard("Twin");
  await user.click(document.body);
  await unchosen(input, "Twin");
  expect(selected).toBeUndefined();
});
it("offers on a click, and in the dialog, only what its filters allow", async () => {
  const services = createServices(startData);
  const user = userEvent.setup();
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <ReferencePicker
          id="branch"
          label="Client"
          endpoint="/api/v1/models/source.branch/"
          only={{ repository: "4", filter: "present" }}
          value={null}
          onChange={vi.fn()}
        />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  await user.click(screen.getByRole("combobox", { name: "Client" }));
  await screen.findByRole("option", { name: "Permitted client" });
  await searchMore(user);
  await waitFor(() => expect(requests.length).toBeGreaterThan(1));
  for (const url of requests) {
    expect(url.searchParams.get("repository")).toBe("4");
    expect(url.searchParams.get("filter")).toBe("present");
  }
});
it("marks no row for a mouse that rests where the list opens", async () => {
  const { user } = mount();
  await user.click(screen.getByRole("combobox", { name: "Client" }));
  const more = await screen.findByRole("option", { name: "Search more…" });
  // the pointer is over the row, and has not moved
  fireEvent.pointerEnter(more, { pointerType: "mouse" });
  fireEvent.mouseEnter(more);
  await new Promise((resolve) => window.setTimeout(resolve, 50));
  expect(more.dataset.focused).toBeUndefined();
  fireEvent.pointerMove(more, { pointerType: "mouse" });
  await waitFor(() => expect(more.dataset.focused).toBe("true"));
});
it("puts the full name back when the chosen record is picked again", async () => {
  results = [{ id: 1, name: "Permitted one" }];
  const { user } = mount(37, "Permitted client");
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.tripleClick(input);
  await user.keyboard("Perm");
  await screen.findByRole("option", { name: "Permitted one" });
  // the chosen record is still among the rows, though the words hide it from the eye
  await user.click(screen.getByRole("option", { name: "Permitted client" }));
  await new Promise((resolve) => window.setTimeout(resolve, 100));
  expect(screen.queryByText("Choose one from the list.")).toBeNull();
  expect(selected).toBeUndefined();
});
