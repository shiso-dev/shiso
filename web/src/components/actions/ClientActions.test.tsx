import { lazy } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import { QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { makeRouter } from "../../router";
import { startData } from "../../test-data";
import { createServices, ServicesContext } from "../../lib/services";
import { clientActions, type ClientActionProps } from "./registry";

afterEach(() => vi.unstubAllGlobals());
const load = vi.fn(async () => ({
  default: ({ parameters }: ClientActionProps) => (
    <h1>Restricted action {parameters.message}</h1>
  ),
}));
clientActions.add("test_restricted", lazy(load));
function mount(tag = "test_restricted") {
  const data = {
    ...startData,
    navigation: {
      hash: "proof",
      version: 2,
      apps: [
        {
          key: "proof",
          label: "Proof",
          items: [
            {
              key: "proof",
              label: "Proof",
              route: "/actions/proof",
              action: { type: "client" as const, tag, parameters: {} },
            },
          ],
        },
      ],
    },
  };
  const services = createServices(data);
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/actions/proof"] }),
  );
  render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
  return services;
}
it("never imports a registered action when its supplied tag is refused", async () => {
  load.mockClear();
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async (input) =>
        new Response(
          JSON.stringify(
            String(input).includes("client-actions") ? {} : { count: 0 },
          ),
          { status: String(input).includes("client-actions") ? 404 : 200 },
        ),
    ),
  );
  mount();
  await screen.findByRole("alert");
  expect(
    screen.queryByRole("heading", { name: /Restricted action/ }),
  ).toBeNull();
  expect(load).not.toHaveBeenCalled();
});
it("removes a previously authorized action after live permission revocation", async () => {
  let allowed = true;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input) =>
      String(input).includes("client-actions")
        ? new Response(
            JSON.stringify({
              type: "client",
              tag: "test_restricted",
              parameters: { message: "from server" },
            }),
            { status: allowed ? 200 : 404 },
          )
        : new Response(JSON.stringify({ count: 0 })),
    ),
  );
  const services = mount();
  expect(
    await screen.findByRole("heading", {
      name: "Restricted action from server",
    }),
  ).toBeTruthy();
  allowed = false;
  await act(async () => {
    await services.queryClient.invalidateQueries({
      queryKey: ["client-action"],
    });
  });
  await screen.findByRole("alert");
  await waitFor(() =>
    expect(
      screen.queryByRole("heading", { name: /Restricted action/ }),
    ).toBeNull(),
  );
});
it("does not render unknown tags", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ count: 0 }))),
  );
  mount("not_registered");
  expect(
    await screen.findByRole("heading", { name: "Page not found" }),
  ).toBeTruthy();
});
