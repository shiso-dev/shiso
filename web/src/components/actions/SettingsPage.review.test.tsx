/** What the first user review of the settings pages asked for. */
import { afterEach, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { makeRouter } from "../../router";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";

afterEach(() => vi.unstubAllGlobals());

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
const LIMIT = field("widgets__memory", "Memory (MB)", {
  value_input: NUMBER,
  default: "0",
  default_text: "No limit",
});
const FIELDS = [LIMIT];

type Values = Record<string, string | null>;
const section = (values: Values, different: object[]) => ({
  ...values,
  inherited_settings: Object.fromEntries(
    FIELDS.map((f) => [f.name, { value: f.default, source: null }]),
  ),
  different_for: different,
  form: [
    { heading: "Storage room", fields: FIELDS },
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

const input = () => screen.getByLabelText("Memory (MB)") as HTMLInputElement;

it("shows the word for 0 grey and under a changed value", async () => {
  const { user } = await open();
  expect(input().placeholder).toBe("No limit");
  await user.type(input(), "500");
  expect(screen.getByText("Default: No limit")).toBeTruthy();
});

it("goes back to the default by the button beside it", async () => {
  const { user } = await open({ values: { widgets__memory: "500" } });
  await user.click(screen.getByRole("button", { name: "Reset" }));
  expect(input().value).toBe("");
  expect(screen.queryByRole("button", { name: "Reset" })).toBeNull();
});

it("says under Different for the level and each value", async () => {
  await open({
    different: [
      {
        model: "tenancy.client",
        level: "client",
        id: "3",
        name: "Acme",
        settings: ["widgets__memory"],
        values: { widgets__memory: "4096" },
      },
    ],
  });
  const line = screen.getByRole("link", { name: "Acme" }).closest("li")!;
  expect(line.textContent).toContain("Acme (client)");
  expect(line.textContent).toContain("Memory (MB): 4096");
});

it("is a record's sheet, so the line with Save stays in view", async () => {
  await open();
  expect(input().closest("[data-record-sheet]")).not.toBeNull();
});

it("says on leaving who the values count for", async () => {
  const { router, user } = await open();
  await user.type(input(), "5");
  act(() => void router.navigate({ to: "/settings/gears" }));
  expect(
    await screen.findByText(
      /count for all clients without a value of their own/,
    ),
  ).toBeTruthy();
});
