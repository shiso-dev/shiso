import { beforeAll, afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData, warmViews } from "../../test-data";
import type { ViewMetadata } from "../../lib/view-types";

beforeAll(warmViews, 60_000);
afterEach(() => vi.unstubAllGlobals());
it.each([
  ["observed", { freshness: "unknown", observed_at: null }, "Not checked yet"],
  ["person", { id: 7, display_name: "Sam Person" }, "Sam Person"],
  [
    "reference",
    [{ type: "environment", id: 2, name: "Related staging" }],
    "Related staging",
  ],
] as const)(
  "keeps the %s widget when it becomes the first column, with or without the record column",
  async (widget, value, label) => {
    for (const showName of [true, false]) {
      const metadata: ViewMetadata = {
        hash: `columns-${widget}`,
        create: { allowed: false },
        actions: [],
        filters: {
          type: "filters",
          key: "filters",
          label: "Filters",
          children: [],
        },
        list: {
          type: "list",
          key: "environments.list",
          label: "Environments",
          group_by: [{ key: "kind", label: "Type" }],
          children: [
            { type: "field", key: "name", field: "name", label: "Environment" },
            {
              type: "field",
              key: "value",
              field: "value",
              label: "Details",
              widget,
              looks: {
                unknown: {
                  label: "Not checked yet",
                  tone: "neutral",
                  icon: "unknown",
                },
              },
            },
          ],
        },
        form: {
          type: "form",
          key: "form",
          label: "Environment",
          title: "name",
          children: [
            { type: "field", key: "name", field: "name", label: "Name" },
          ],
        },
      };
      const record = { id: 1, name: "Environment 1", value };
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: URL) => {
          const path = new URL(input).pathname;
          const data = path.includes("/view-preferences/")
            ? { columns: ["value", ...(showName ? ["name"] : [])] }
            : path.includes("/views/")
              ? metadata
              : path.endsWith("/1")
                ? record
                : { count: 1, next: null, previous: null, results: [record] };
          return new Response(JSON.stringify(data));
        }),
      );
      const router = makeRouter(
        createMemoryHistory({ initialEntries: ["/environments"] }),
      );
      const mounted = render(<App startData={startData} router={router} />);
      const user = userEvent.setup();
      expect(
        (
          await screen.findByRole(
            "rowheader",
            { name: new RegExp(label) },
            { timeout: 5000 },
          )
        ).textContent,
      ).toContain(label);
      expect(
        Boolean(screen.queryByRole("link", { name: "Environment 1" })),
      ).toBe(showName);
      const row = screen.getAllByRole("row").at(-1)!;
      row.focus();
      await user.keyboard("{Enter}");
      await screen.findByRole("heading", { name: "Environment 1" });
      mounted.unmount();
    }
  },
);
