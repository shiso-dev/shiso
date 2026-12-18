import { beforeAll, afterEach, beforeEach, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { ViewMetadata } from "../../lib/view-types";

/** Decision 0133: one Idempotency-Key per save intent. */
const field = (name: string, label: string) => ({
  type: "field" as const,
  key: name,
  field: name,
  label,
  input: { type: "text" as const, required: true, max_length: 200 },
});
const metadata: ViewMetadata = {
  hash: "keys",
  create: { allowed: true },
  actions: [],
  filters: { type: "filters", key: "filters", label: "Filters", children: [] },
  list: {
    type: "list",
    key: "list",
    label: "Clients",
    children: [{ type: "field", key: "name", field: "name", label: "Client" }],
  },
  form: {
    type: "form",
    key: "form",
    label: "Client",
    title: "name",
    children: [
      {
        type: "header",
        key: "header",
        label: "Header",
        children: [
          { type: "button", key: "edit", action: "edit", label: "Edit client" },
        ],
      },
      {
        type: "group",
        key: "details",
        label: "Client",
        children: [field("name", "Name"), field("slug", "Short name")],
      },
    ],
  },
};
let sent: { method: string; key: string | null }[];
let networkDown: boolean;
beforeAll(warmViews, 60_000);
beforeEach(() => {
  sent = [];
  networkDown = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: URL, options?: RequestInit) => {
      const url = new URL(input.toString());
      const method = options?.method ?? "GET";
      if (method !== "GET") {
        sent.push({
          method,
          key: new Headers(options?.headers).get("Idempotency-Key"),
        });
        if (networkDown) throw new TypeError("Failed to fetch");
        return new Response(
          JSON.stringify({ id: 3, name: "Offline client", slug: "o" }),
          { status: method === "POST" ? 201 : 200 },
        );
      }
      if (url.pathname.includes("/view-preferences/"))
        return new Response(JSON.stringify({ columns: ["name"] }));
      return new Response(
        JSON.stringify(
          url.pathname.includes("/views/")
            ? metadata
            : /tenancy\.client\/\d+$/.test(url.pathname)
              ? {
                  id: 3,
                  name: "Offline client",
                  slug: "o",
                  actions: { edit: { allowed: true } },
                }
              : { count: 0, next: null, previous: null, results: [] },
        ),
      );
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

it("reuses the key when the save kept while offline is sent again, and gives a new save a new key", async () => {
  const router = makeRouter(
    createMemoryHistory({ initialEntries: ["/clients/new"] }),
  );
  render(<App startData={startData} router={router} />);
  const user = userEvent.setup();
  await user.type(
    await screen.findByRole("textbox", { name: "Name" }, { timeout: 5000 }),
    "Offline client",
  );
  await user.type(screen.getByRole("textbox", { name: "Short name" }), "o");
  networkDown = true;
  await user.click(screen.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(sent.length).toBe(1));
  networkDown = false;
  await user.click(screen.getByRole("button", { name: "Save changes" }));
  await waitFor(() =>
    expect(router.state.location.pathname).toBe("/clients/3"),
  );
  const posts = sent.filter((write) => write.method === "POST");
  expect(posts.length).toBe(2);
  expect(posts[0].key).toBeTruthy();
  expect(posts[1].key).toBe(posts[0].key);
  // The next save is a new intent.
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByRole("textbox", { name: "Name" }), " 2");
  await user.click(screen.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(sent.at(-1)?.method).toBe("PATCH"));
  expect(sent.at(-1)?.key).toBeTruthy();
  expect(sent.at(-1)?.key).not.toBe(posts[0].key);
});
