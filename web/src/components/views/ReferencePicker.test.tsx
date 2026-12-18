import { useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import axe from "axe-core";
import ReferencePicker from "./ReferencePicker";

let requests: URL[];
let selected: unknown;
let fail: boolean;
beforeEach(() => {
  requests = [];
  selected = undefined;
  fail = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL) => {
      requests.push(new URL(input.toString()));
      return fail
        ? new Response("Failure", { status: 503 })
        : new Response(
            JSON.stringify({
              count: 1,
              next: null,
              previous: null,
              results: [{ id: 37, name: "Permitted client" }],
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
      <QueryClientProvider client={client}>
        <Harness />
      </QueryClientProvider>,
    ),
    user: userEvent.setup(),
  };
}
it("does not preload a list and queries only the server after two characters", async () => {
  const { user } = mount();
  const input = screen.getByRole("combobox", { name: "Client" });
  await user.click(input);
  await user.type(input, "P");
  await new Promise((resolve) => window.setTimeout(resolve, 300));
  expect(requests).toEqual([]);
  await user.type(input, "e");
  await screen.findByRole("option", { name: "Permitted client" });
  expect(requests[0]?.pathname).toBe("/api/v1/models/tenancy.client/");
  expect(requests[0]?.searchParams.get("search")).toBe("Pe");
  expect(requests[0]?.searchParams.get("page_size")).toBe("25");
  await user.keyboard("{ArrowDown}{Enter}");
  await waitFor(() => expect(selected).toBe("37"));
  expect((input as HTMLInputElement).value).toBe("Permitted client");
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
  expect(selected).toBeNull();
});
it("shows a retryable server failure and never invents a choice", async () => {
  fail = true;
  const { user } = mount();
  await user.type(screen.getByRole("combobox", { name: "Client" }), "Pe");
  const retry = await screen.findByRole("button", { name: "Try again" });
  expect(screen.queryByRole("option", { name: "Permitted client" })).toBeNull();
  fail = false;
  await user.click(retry);
  await waitFor(() => expect(requests.length).toBe(2));
  await waitFor(() =>
    expect(screen.getByRole("status").textContent).toContain(
      "1 matching client",
    ),
  );
});
