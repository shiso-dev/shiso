/** What the second user review of the settings pages asked for. */
import { afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { makeRouter } from "../../router";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";

afterEach(() => vi.unstubAllGlobals());

const RANGE = "Suggested: 1 to 100.";
const UNSAVED = `${RANGE} You can still save it.`;

async function open(stored: string, differentFor: object[] = []) {
  const body = {
    widgets__copies: stored,
    inherited_settings: { widgets__copies: { value: "5", source: null } },
    different_for: differentFor,
    form: [
      {
        heading: "Storage room",
        fields: [
          {
            name: "widgets__copies",
            label: "Copies kept",
            help: "How many.",
            value_input: { type: "text", inputmode: "numeric" },
            default: "5",
            default_text: "5",
            minimum: 1,
            maximum: 100,
            warning: UNSAVED,
            warning_level: "range",
            other_warning: RANGE,
          },
        ],
      },
    ],
  };
  const action = {
    type: "client" as const,
    tag: "settings_section",
    parameters: { section: "widgets" },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: unknown) => {
      const url = String(input instanceof Request ? input.url : input);
      if (url.includes("client-actions"))
        return new Response(JSON.stringify(action));
      return new Response(JSON.stringify(body));
    }),
  );
  const services = createServices({
    ...startData,
    navigation: {
      hash: "settings",
      version: 2,
      apps: [
        {
          key: "base.menu_settings",
          label: "Settings",
          items: [
            {
              key: "widgets",
              label: "Widgets",
              route: "/settings/widgets",
              action,
            },
          ],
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
  await screen.findByLabelText("Copies kept", {}, { timeout: 5000 });
  return userEvent.setup();
}

const input = () => screen.getByLabelText("Copies kept") as HTMLInputElement;

it("says only the range of a stored value outside it, with Reset behind it", async () => {
  const user = await open("3000");
  const reset = screen.getByRole("button", { name: "Reset" });
  expect(reset.closest("p")!.textContent).toBe(`${RANGE}Reset`);
  expect(screen.queryByText(/You can still save it/)).toBeNull();
  await user.click(reset);
  expect(input().value).toBe("");
});

it("says one can save it only while the typed value is not saved", async () => {
  const user = await open("3000");
  await user.type(input(), "0");
  expect(screen.getByText(UNSAVED)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Reset" })).toBeNull();
});

it("writes another record's number as that record does", async () => {
  await open("5", [
    {
      model: "widgets.shelf",
      level: "shelf",
      id: "1",
      name: "North",
      settings: ["widgets__copies"],
      values: { widgets__copies: "2000" },
    },
  ]);
  expect(screen.getByText("Copies kept: 2,000")).toBeTruthy();
});
