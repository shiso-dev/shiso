import { afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { createMemoryHistory } from "@tanstack/react-router";
import { App } from "../../App";
import { makeRouter } from "../../router";
import { startData } from "../../test-data";
import type { ViewMetadata } from "../../lib/view-types";
import { FieldValue } from "./Fields";
import { ListPager } from "./ListPager";
import userEvent from "@testing-library/user-event";

afterEach(() => vi.unstubAllGlobals());
it.each([
  [0, "10", "10"],
  [25, "35", "10"],
  [0, "101", undefined],
  [0, "0", undefined],
] as const)(
  "edits the range end at start %s to %s",
  async (start, value, expected) => {
    const resize = vi.fn();
    render(
      <ListPager
        page={{
          count: 100,
          results: [{ id: 1 }, { id: 2 }],
          next: null,
          previous: null,
        }}
        start={start}
        size={25}
        step={() => {}}
        resize={resize}
      />,
    );
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Rows per page" }));
    const input = screen.getByRole("spinbutton", { name: "Rows per page" });
    await user.clear(input);
    await user.type(input, value);
    await user.keyboard("{Enter}");
    if (expected) expect(resize).toHaveBeenCalledWith(expected);
    else expect(resize).not.toHaveBeenCalled();
  },
);
it.each([true, false])(
  "renders one visible tab as ordinary content only when it holds a labelled block (%s), after record visibility trimming",
  async (block) => {
    const metadata: ViewMetadata = {
      hash: "single-tab",
      create: { allowed: false },
      actions: [],
      list: { type: "list", key: "list", label: "Clients", children: [] },
      filters: {
        type: "filters",
        key: "filters",
        label: "Filters",
        children: [],
      },
      form: {
        type: "form",
        key: "form",
        label: "Client",
        title: "name",
        activity: true,
        children: [
          {
            type: "tab",
            key: "summary",
            label: "Summary",
            children: [
              {
                type: "field",
                key: "slug",
                field: "slug",
                label: "Short name",
                block,
              },
            ],
          },
          {
            type: "tab",
            key: "hidden",
            label: "Hidden",
            visible: [["name", "=", "Another client"]],
            children: [
              {
                type: "field",
                key: "secret",
                field: "secret",
                label: "Secret",
              },
            ],
          },
        ],
      },
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async (input: URL) =>
          new Response(
            JSON.stringify(
              new URL(input).pathname.includes("/views/")
                ? metadata
                : {
                    id: 1,
                    name: "Client one",
                    slug: "client-one",
                    secret: "hidden-value",
                  },
            ),
          ),
      ),
    );
    render(
      <App
        startData={startData}
        router={makeRouter(
          createMemoryHistory({ initialEntries: ["/clients/1"] }),
        )}
      />,
    );
    await screen.findByRole("heading", { name: "Client one" });
    expect(screen.queryByRole("tablist") === null).toBe(block);
    expect(screen.queryByRole("tabpanel") === null).toBe(block);
    expect(screen.getByText("client-one")).toBeTruthy();
    expect(screen.queryByText("Summary") === null).toBe(block);
    expect(screen.queryByText("hidden-value")).toBeNull();
    expect(
      screen.getByRole("region", { name: "Activity" }).className,
    ).toContain("card");
  },
);
it.each([0, 1, 20])("renders the count %s as a number", (count) => {
  render(
    <FieldValue
      node={{
        type: "field",
        key: "count",
        field: "count",
        label: "Count",
        widget: "number",
      }}
      record={{ id: 1, count }}
    />,
  );
  expect(screen.getByText(String(count)).className).toContain("number");
});
