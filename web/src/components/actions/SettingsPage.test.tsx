/** A page of Settings, Projects, as a person uses it. The subject and every word are made up: the
 * page draws whatever the server says, so a new module needs no change in the web code. */
import { afterEach, expect, it, vi } from "vitest";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { makeRouter } from "../../router";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";

afterEach(() => vi.unstubAllGlobals());

const WARNING = "This value is outside the suggested range (100 to 4000).";
const NUMBER = { type: "text", inputmode: "numeric" };
const field = (name: string, label: string, more: object) => ({
  name,
  label,
  help: `What ${label} does.`,
  value_input: {},
  default: "",
  default_text: "",
  minimum: null,
  maximum: null,
  warning: "",
  warning_level: "",
  other_warning: "",
  ...more,
});
const MEMORY = field("widgets__memory", "Memory (MB)", {
  value_input: NUMBER,
  default: "2048",
  default_text: "2048",
  minimum: 100,
  maximum: 4000,
  warning: WARNING,
  warning_level: "range",
});
const KEEP = field("widgets__keep", "Copies kept", {
  value_input: NUMBER,
  default: "7",
  default_text: "7",
});
const SEND = field("widgets__send", "Send a copy", {
  value_input: { type: "checkbox", required: false },
  default: "true",
  default_text: "Yes",
});
const EVERY = field("widgets__every", "Run", {
  value_input: {
    type: "select",
    choices: [
      { value: "d", label: "Every day" },
      { value: "w", label: "Every week" },
    ],
  },
  default: "d",
  default_text: "Every day",
});
const FIELDS = [MEMORY, KEEP, SEND, EVERY];

type Values = Record<string, string | null>;
const section = (values: Values, different: object[]) => ({
  ...values,
  inherited_settings: Object.fromEntries(
    FIELDS.map((f) => [f.name, { value: f.default, source: null }]),
  ),
  different_for: different,
  form: [
    { heading: "Storage room", fields: [MEMORY, KEEP] },
    { heading: "Sending", fields: [SEND, EVERY] },
  ],
});

const PAGES = { widgets: "Widgets", gears: "Gears" };
const item = (name: string, label: string) => ({
  key: name,
  label,
  route: `/settings/${name}`,
  action: {
    type: "client" as const,
    tag: "settings_section",
    parameters: { section: name },
  },
});

async function open({
  values = {},
  different = [] as object[],
  refusal,
}: { values?: Values; different?: object[]; refusal?: object } = {}) {
  const stored: Values = {
    widgets__memory: null,
    widgets__keep: "9",
    widgets__send: null,
    widgets__every: null,
    ...values,
  };
  const saves: unknown[] = [];
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: unknown, init?: RequestInit) => {
      const url = String(input instanceof Request ? input.url : input);
      if (url.includes("client-actions")) {
        const name = url.includes("gears") ? "gears" : "widgets";
        return json(item(name, PAGES[name]).action);
      }
      if (url.includes("/api/v1/settings/")) {
        if (init?.method === "PATCH") {
          const sent = JSON.parse(String(init.body)) as Values;
          saves.push(sent);
          if (refusal) return json(refusal, 400);
          Object.assign(stored, sent);
        }
        return json(section(stored, different));
      }
      return json({ count: 0 });
    }),
  );
  const services = createServices({
    ...startData,
    navigation: {
      hash: "settings",
      version: 2,
      apps: [
        // the records under Different for are found through these
        ...startData.navigation.apps,
        {
          key: "base.menu_settings",
          label: "Settings",
          items: Object.entries(PAGES).map(([name, label]) =>
            item(name, label),
          ),
        },
      ],
    },
  });
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/settings/widgets"] }),
  );
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  await screen.findByLabelText("Memory (MB)", {}, { timeout: 5000 });
  return { router, saves, user: userEvent.setup() };
}

const input = (label: string) =>
  screen.getByLabelText(label) as HTMLInputElement;
const save = () => screen.getByRole("button", { name: "Save changes" });
const discard = () => screen.getByRole("button", { name: "Discard changes" });
const off = (button: HTMLElement) =>
  button.getAttribute("aria-disabled") === "true" ||
  (button as HTMLButtonElement).disabled;
const choice = (label: string) =>
  // the choice itself, not its help mark
  screen.getByRole("button", { name: new RegExp(`^(?!Help:).*${label}`) });
const question = () =>
  screen.queryByRole("dialog") ?? screen.queryByRole("alertdialog");
async function leave(router: ReturnType<typeof makeRouter>) {
  act(() => void router.navigate({ to: "/settings/gears" }));
  await waitFor(() => expect(question()).not.toBeNull());
  return within(question()!);
}

it("shows every value at once, under the headings and with the help of the server", async () => {
  await open();
  for (const heading of ["Storage room", "Sending"])
    expect(screen.getByText(heading)).toBeTruthy();
  expect(input("Memory (MB)").readOnly).toBe(false);
  expect(input("Memory (MB)").inputMode).toBe("numeric");
  expect(input("Copies kept").value).toBe("9");
  expect(choice("Send a copy")).toBeTruthy();
  expect(choice("Run")).toBeTruthy();
  for (const { label } of FIELDS)
    expect(screen.getByRole("button", { name: `Help: ${label}` })).toBeTruthy();
  expect(
    input("Memory (MB)").compareDocumentPosition(input("Copies kept")) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Edit/ })).toBeNull();
  expect(document.body.textContent).not.toContain("widgets__");
  expect(screen.queryByText("Different for")).toBeNull();
});

it("shows the default in grey where nothing is chosen, and names it under a changed value", async () => {
  await open();
  expect(input("Memory (MB)").value).toBe("");
  expect(input("Memory (MB)").placeholder).toBe("2048");
  expect(screen.getByText("Default: 7")).toBeTruthy();
  expect(screen.queryByText("Default: 2048")).toBeNull();
});

it("says which choice is the default", async () => {
  const { user } = await open();
  await user.click(choice("Send a copy"));
  expect(screen.getByRole("option", { name: "Yes (default)" })).toBeTruthy();
  expect(screen.getByRole("option", { name: "No" })).toBeTruthy();
  await user.keyboard("{Escape}");
  await user.click(choice("Run"));
  expect(
    screen.getByRole("option", { name: "Every day (default)" }),
  ).toBeTruthy();
  expect(screen.getByRole("option", { name: "Every week" })).toBeTruthy();
});

it("has Save and Discard from the start, off until something changed", async () => {
  const { user } = await open();
  expect(off(save())).toBe(true);
  expect(off(discard())).toBe(true);
  await user.type(input("Memory (MB)"), "300");
  expect(off(save())).toBe(false);
  expect(off(discard())).toBe(false);
  await user.click(discard());
  expect(input("Memory (MB)").value).toBe("");
  expect(off(save())).toBe(true);
});

it("saves only the fields that were changed", async () => {
  const { user, saves } = await open();
  await user.type(input("Memory (MB)"), "300");
  await user.click(save());
  await waitFor(() => expect(saves).toEqual([{ widgets__memory: "300" }]));
  await waitFor(() => expect(off(save())).toBe(true));
  expect(input("Memory (MB)").value).toBe("300");
});

it("saves a choice with Ctrl S", async () => {
  const { user, saves } = await open();
  await user.click(choice("Run"));
  await user.click(screen.getByRole("option", { name: "Every week" }));
  await user.keyboard("{Control>}s{/Control}");
  await waitFor(() => expect(saves).toEqual([{ widgets__every: "w" }]));
});

it("puts the default back when a field is emptied and saved", async () => {
  const { user, saves } = await open();
  await user.clear(input("Copies kept"));
  await user.click(save());
  await waitFor(() => expect(saves).toHaveLength(1));
  const sent = saves[0] as Values;
  expect(Object.keys(sent)).toEqual(["widgets__keep"]);
  expect(sent.widgets__keep || null).toBeNull();
  expect(input("Copies kept").placeholder).toBe("7");
});

it("warns under a field while one types outside the suggested range, and saves all the same", async () => {
  const { user, saves } = await open();
  expect(screen.queryByText(WARNING)).toBeNull();
  await user.type(input("Memory (MB)"), "5000");
  expect(screen.getByText(WARNING)).toBeTruthy();
  await user.click(save());
  await waitFor(() => expect(saves).toEqual([{ widgets__memory: "5000" }]));
});

it("shows each refusal once, at its field, and puts the focus in the first", async () => {
  const keep = "The value must be at most 10,000.";
  const memory = "The value must be at least 1.";
  const { user, router } = await open({
    // the server names them in another order than the page shows them
    refusal: { widgets__keep: [keep], widgets__memory: [memory] },
  });
  await user.type(input("Memory (MB)"), "0");
  await user.type(input("Copies kept"), "9999");
  await user.click(save());
  await waitFor(() => expect(screen.getAllByText(keep)).toHaveLength(1));
  expect(screen.getAllByText(memory)).toHaveLength(1);
  await waitFor(() =>
    expect(document.activeElement).toBe(input("Memory (MB)")),
  );
  expect(input("Copies kept").value).toBe("99999");
  expect(router.state.location.pathname).toBe("/settings/widgets");
});

it("asks before leaving with changes, and stays on Stay", async () => {
  const { user, router, saves } = await open();
  await user.type(input("Memory (MB)"), "300");
  const asked = await leave(router);
  for (const name of ["Save", "Stay", "Discard"])
    expect(asked.getByRole("button", { name })).toBeTruthy();
  await user.click(asked.getByRole("button", { name: "Stay" }));
  await waitFor(() => expect(question()).toBeNull());
  expect(router.state.location.pathname).toBe("/settings/widgets");
  expect(input("Memory (MB)").value).toBe("300");
  expect(saves).toEqual([]);
});

it.each([
  ["Save", [{ widgets__memory: "300" }]],
  ["Discard", []],
])("leaves after %s in the question on leaving", async (name, sent) => {
  const { user, router, saves } = await open();
  await user.type(input("Memory (MB)"), "300");
  await user.click((await leave(router)).getByRole("button", { name }));
  await waitFor(() =>
    expect(router.state.location.pathname).toBe("/settings/gears"),
  );
  expect(saves).toEqual(sent);
});

it("stays on the page when the Save asked for on leaving is refused", async () => {
  const refused = "The value must be at most 10,000.";
  const { user, router } = await open({
    refusal: { widgets__keep: [refused] },
  });
  await user.type(input("Copies kept"), "9999");
  await user.click((await leave(router)).getByRole("button", { name: "Save" }));
  expect(await screen.findByText(refused)).toBeTruthy();
  expect(router.state.location.pathname).toBe("/settings/widgets");
});

it("lets the browser ask before the tab is closed with changes", async () => {
  const { user } = await open();
  const closing = () => {
    const event = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  };
  expect(closing()).toBe(false);
  await user.type(input("Memory (MB)"), "300");
  expect(closing()).toBe(true);
});

it("names under Different for each record with its own value, as a link", async () => {
  await open({
    different: [
      {
        model: "tenancy.client",
        level: "client",
        id: "3",
        name: "Acme",
        settings: ["widgets__memory", "widgets__keep"],
      },
    ],
  });
  expect(screen.getByText("Different for")).toBeTruthy();
  const link = screen.getByRole("link", { name: "Acme" });
  expect(link.getAttribute("href")).toBe("/clients/3#tab=settings");
  const line = link.closest("li, tr")!;
  expect(line.textContent).toContain("Memory (MB)");
  expect(line.textContent).toContain("Copies kept");
});
