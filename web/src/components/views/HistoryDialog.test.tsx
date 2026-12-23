/** Clear history confirms the number of entries the person saw; the server refuses another one. */
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ComponentType } from "react";
import { getNotifications } from "../../lib/notifications";
import Plain from "./HistoryDialog";

const HistoryDialog = Plain as ComponentType<Record<string, unknown>>;
let client: QueryClient;
vi.mock("../../lib/services", () => ({
  useServices: () => ({ queryClient: client, startData: { csrf_token: "t" } }),
}));
let count: number;
let answers: Response[];
let bodies: unknown[];
const close = vi.fn();

beforeEach(() => {
  bodies = [];
  close.mockClear();
  client = new QueryClient();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_: URL, init?: RequestInit) => {
      if (init?.method !== "POST")
        return new Response(JSON.stringify({ count, results: [] }));
      bodies.push(JSON.parse(String(init.body)));
      return answers.shift()!;
    }),
  );
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});
function open(entries: number) {
  count = entries;
  render(
    <QueryClientProvider client={client}>
      <HistoryDialog
        sentence="It cannot be undone."
        config={{
          model: "agents.Host",
          endpoint: "/api/v1/models/agents.host/",
          route: "/hosts",
          label: "Servers",
        }}
        record={{ id: 3 }}
        name="web-01"
        close={close}
      />
    </QueryClientProvider>,
  );
}
const confirm = () => screen.findByRole("button", { name: "Clear history" });

it("names the record and the number, and sends that number", async () => {
  answers = [new Response('{"count": 37}')];
  open(37);
  expect(
    await screen.findByRole("heading", {
      name: "Clear the history of web-01?",
    }),
  ).toBeTruthy();
  await screen.findByText("37 entries and their files are deleted for good.");
  screen.getByText("It cannot be undone.");
  await userEvent.click(await confirm());
  await waitFor(() => expect(close).toHaveBeenCalled());
  expect(bodies).toEqual([{ count: 37 }]);
  expect(getNotifications().polite.message).toBe(
    "The history of web-01 was cleared.",
  );
});

it("shows the new number after a refusal and asks again, never by itself", async () => {
  const detail = "The history changed since you confirmed.";
  answers = [
    new Response(JSON.stringify({ detail, count: 38 }), { status: 409 }),
    new Response('{"count": 38}'),
  ];
  open(37);
  await screen.findByText(/^37 entries/);
  await userEvent.click(await confirm());
  expect((await screen.findByRole("alert")).textContent).toBe(detail);
  await screen.findByText("38 entries and their files are deleted for good.");
  expect(bodies).toHaveLength(1);
  expect(close).not.toHaveBeenCalled();
  await userEvent.click(await confirm());
  await waitFor(() => expect(close).toHaveBeenCalled());
  expect(bodies).toEqual([{ count: 37 }, { count: 38 }]);
});

it.each([
  [1, "1 entry and its files are deleted for good.", false],
  [0, "There is nothing to clear.", true],
])("words %s entries", async (entries, words, disabled) => {
  open(entries);
  await screen.findByText(words);
  expect(Boolean(screen.queryByText("It cannot be undone."))).toBe(!disabled);
  expect((await confirm()).hasAttribute("disabled")).toBe(disabled);
});
