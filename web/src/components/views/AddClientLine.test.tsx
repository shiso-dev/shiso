import { afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { StartData } from "../../api/start-data";
import type { ViewMetadata } from "../../lib/view-types";

// Who may not add a client or a project reads one quiet line on the list where New would stand.

const REASON =
  "Only people with the permission Add clients and projects can add one.";
const data: StartData = {
  ...startData,
  navigation: {
    ...startData.navigation,
    apps: [
      ...startData.navigation.apps,
      {
        key: "tenancy.menu_test",
        label: "Records",
        items: [
          {
            key: "tenancy.menu_test_clients",
            label: "Clients",
            route: "/clients",
            action: {
              type: "window" as const,
              model: "tenancy.Client",
              views: ["list", "form"],
              parameters: {},
            },
          },
        ],
      },
    ],
  },
};
let create: Record<string, unknown>;
const metadata = () =>
  ({
    hash: `client-${JSON.stringify(create)}`,
    resource: {
      model: "tenancy.Client",
      endpoint: "/api/v1/models/tenancy.client/",
      route: "/clients",
      label: "Clients",
    },
    create,
    actions: [],
    filters: {
      type: "filters",
      key: "filters",
      label: "Filters",
      children: [],
    },
    list: {
      type: "list",
      key: "list",
      label: "Clients",
      children: [{ type: "field", key: "name", field: "name", label: "Name" }],
    },
    form: {
      type: "form",
      key: "form",
      label: "Client",
      title: "name",
      children: [
        {
          type: "field",
          key: "name",
          field: "name",
          label: "Name",
          input: { type: "text" },
        },
      ],
    },
  }) as unknown as ViewMetadata;
beforeAll(warmViews, 60_000);
beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      const url = new URL(input.toString());
      if (url.pathname.includes("/view-preferences/"))
        return new Response(JSON.stringify({ columns: ["name"] }));
      return new Response(
        JSON.stringify(
          url.pathname.includes("/views/")
            ? metadata()
            : {
                count: 1,
                next: null,
                previous: null,
                results: [{ id: 1, name: "Acme" }],
              },
        ),
      );
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

async function open(answer: Record<string, unknown>) {
  create = answer;
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/clients"] }),
  );
  render(<App startData={data} router={router} />);
  await screen.findByText("Acme", {}, { timeout: 5000 });
}

it("says who may add where New would stand", async () => {
  await open({ allowed: false, reason: REASON, quiet: true });
  expect(screen.getByText(REASON)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "New" })).toBeNull();
});

it("shows New and no line to who may add", async () => {
  await open({ allowed: true });
  expect(await screen.findByRole("button", { name: "New" })).toBeTruthy();
  expect(screen.queryByText(REASON)).toBeNull();
});

it("adds no line for any other refusal", async () => {
  await open({ allowed: false, reason: "Your role does not allow that." });
  expect(screen.queryByText("Your role does not allow that.")).toBeNull();
});
