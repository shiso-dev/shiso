import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryHistory } from "@tanstack/react-router";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "../App";
import { startData } from "../test-data";
import { makeRouter } from "../router";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("keeps settings below the pages, so the marked row stays when the server answers", async () => {
  const setting = {
    kind: "setting",
    id: 7,
    label: "Backups of a project",
    context: "",
    route: "/configuration/7",
  };
  let answer = () => {};
  const answered = new Promise<void>((resolve) => (answer = resolve));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (request: Request | URL | string) => {
      const url = request instanceof Request ? request.url : String(request);
      const search = url.includes("/api/v1/search");
      if (search) await answered;
      return new Response(
        JSON.stringify({ count: 0, results: search ? [setting] : [] }),
        { headers: { "Content-Type": "application/json" } },
      );
    }),
  );
  const router = makeRouter(createMemoryHistory({ initialEntries: ["/"] }));
  const user = userEvent.setup();
  render(<App startData={startData} router={router} />);
  await user.click(await screen.findByRole("button", { name: "Search" }));
  await user.type(screen.getByRole("combobox"), "project");
  const marked = () => screen.getByRole("option", { selected: true });
  await waitFor(() => expect(marked().textContent).toContain("Projects"));
  answer();
  await screen.findByRole("option", { name: "Backups of a project" });
  expect(marked().textContent).toContain("Projects");
  const headings = screen
    .getAllByRole("listbox")
    .flatMap((list) => [...list.querySelectorAll("h3")]);
  expect(headings.map((h) => h.textContent)).toEqual(["Go to", "Settings"]);
});
