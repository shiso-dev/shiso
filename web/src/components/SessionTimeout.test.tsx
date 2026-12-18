import { act, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory } from "@tanstack/react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "../App";
import { readJSON, signIn } from "../api/client";
import { createServices, ServicesContext } from "../lib/services";
import { holdUnsaved } from "../lib/unsaved";
import { recordQuery } from "../lib/view-data";
import { makeRouter } from "../router";
import { startData } from "../test-data";
import { SessionTimeout } from "./SessionTimeout";
import { Toasts } from "./Toasts";

const START = startData.session.server_now * 1000;
const sent: { url: string; init?: RequestInit }[] = [];
const channels = new Set<FakeChannel>();
class FakeChannel {
  onmessage: ((event: { data: unknown }) => void) | null = null;
  constructor(public name: string) {
    channels.add(this);
  }
  postMessage(data: unknown) {
    for (const other of channels)
      if (other !== this && other.name === this.name)
        other.onmessage?.({ data });
  }
  close() {
    channels.delete(this);
  }
}

beforeEach(() => {
  vi.useFakeTimers({ now: START });
  vi.stubGlobal("BroadcastChannel", FakeChannel);
  sent.length = 0;
  vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
    sent.push({ url: String(url), init });
    return Promise.resolve(new Response(null, { status: 204 }));
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  channels.clear();
});

const signOut = vi.fn();
function mount() {
  const services = createServices(startData);
  return render(
    <ServicesContext.Provider value={services}>
      <QueryClientProvider client={services.queryClient}>
        <SessionTimeout signOut={signOut} />
        <Toasts />
      </QueryClientProvider>
    </ServicesContext.Provider>,
  );
}
const pass = (seconds: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(seconds * 1000);
  });
const type = (key: string) =>
  act(async () => {
    window.dispatchEvent(new KeyboardEvent("keydown", { key }));
  });
const warning = () =>
  screen.queryByRole("dialog", { name: "Signing out soon" });
const pings = () =>
  sent.filter((call) => call.url.endsWith("/api/v1/session/activity"));

it("warns two minutes before the idle limit, with a counting-down time", async () => {
  mount();
  await pass(3600 - 121);
  expect(warning()).toBeNull();
  await pass(1);
  const dialog = warning()!;
  expect(dialog.textContent).toContain(
    "You'll be signed out in 2:00 because of inactivity.",
  );
  expect(dialog.textContent).not.toContain("Unsaved changes");
  await pass(5);
  expect(warning()!.textContent).toContain("in 1:55 because");
  const stay = screen.getByRole("button", { name: "Stay signed in" });
  expect(document.activeElement).toBe(stay);
});

it("adds the unsaved changes warning only when a form has some", async () => {
  const release = holdUnsaved();
  mount();
  await pass(3600 - 100);
  expect(warning()!.textContent).toContain("Unsaved changes will be lost.");
  release();
});

it("Stay signed in pings the server and closes the dialog", async () => {
  mount();
  await pass(3600 - 60);
  expect(warning()).not.toBeNull();
  expect(pings()).toHaveLength(0);
  await act(async () => {
    screen.getByRole("button", { name: "Stay signed in" }).click();
  });
  expect(warning()).toBeNull();
  expect(pings()).toHaveLength(1);
  expect(pings()[0]!.init?.method).toBe("POST");
  await pass(3600 - 121);
  expect(warning()).toBeNull(); // the whole limit starts again
});

it("Sign out asks the shell to sign out", async () => {
  mount();
  await pass(3600 - 60);
  await act(async () => {
    screen.getByRole("button", { name: "Sign out" }).click();
  });
  expect(signOut).toHaveBeenCalledOnce();
});

it("activity in another tab dismisses the dialog here", async () => {
  mount();
  await pass(3600 - 60);
  expect(warning()).not.toBeNull();
  const otherTab = new FakeChannel("shiso-session-activity");
  await act(async () => {
    otherTab.postMessage(Date.now());
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(warning()).toBeNull();
});

it("typing is reported at most once a minute and keeps the dialog away", async () => {
  mount();
  await pass(3000);
  await type("a");
  expect(pings()).toHaveLength(1); // the first report goes at once
  await type("b");
  expect(pings()).toHaveLength(1);
  await pass(60);
  expect(pings()).toHaveLength(2); // the second waits for the minute
  await pass(3600 - 200);
  expect(warning()).toBeNull();
});

it("shows a toast five minutes before the sign-in's maximum length", async () => {
  mount();
  const step = startData.session.idle_seconds - 200;
  const notice = startData.session.max_seconds - 301;
  for (let at = 0; at < notice; at += step) {
    await type("x");
    await pass(Math.min(step, notice - at));
  }
  expect(screen.queryAllByText(/Your sign-in ends at/)).toHaveLength(0);
  await pass(2);
  expect(
    screen.getAllByText(/Your sign-in ends at \d\d:\d\d\. Save your work\./),
  ).not.toHaveLength(0);
});

it("goes to sign-in, with this route as next, when the limit is reached", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  window.history.pushState({}, "", "/environments?view=list");
  mount();
  await pass(3600);
  expect(go).toHaveBeenCalledWith(
    "/accounts/login/?next=%2Fenvironments%3Fview%3Dlist",
  );
  expect(go).toHaveBeenCalledTimes(1);
});

it("a 401 with the code session_expired goes to sign-in with next", async () => {
  vi.useRealTimers();
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  window.history.pushState({}, "", "/hosts/4");
  vi.mocked(fetch).mockResolvedValue(
    Response.json(
      { code: "session_expired", detail: "ended" },
      { status: 401 },
    ),
  );
  await expect(readJSON("/api/v1/models/agents.host/")).rejects.toThrow();
  expect(go).toHaveBeenCalledWith("/accounts/login/?next=%2Fhosts%2F4");
  go.mockClear();
  vi.mocked(fetch).mockResolvedValue(
    Response.json({ detail: "Invalid token." }, { status: 401 }),
  );
  await expect(readJSON("/api/v1/models/agents.host/")).rejects.toThrow();
  expect(go).not.toHaveBeenCalled(); // another 401 is not an expired session
});

const backgroundHeader = (call: { init?: RequestInit }) =>
  (call.init?.headers as Record<string, string> | undefined)?.[
    "X-SHISO-Background"
  ];

it("refetches and prefetches send the background header, a first read does not", async () => {
  vi.useRealTimers();
  vi.mocked(fetch).mockImplementation((url, init) => {
    sent.push({ url: String(url), init });
    return Promise.resolve(Response.json({ id: 1 }));
  });
  const client = new QueryClient();
  const fresh = {
    ...recordQuery("/api/v1/models/agents.host/", 1),
    staleTime: 0,
  };
  await client.fetchQuery(fresh);
  await client.fetchQuery(fresh);
  await client.prefetchQuery(
    recordQuery("/api/v1/models/agents.host/", 2, true),
  );
  expect(sent.map(backgroundHeader)).toEqual([undefined, "1", "1"]);
});

it("the Attention count in the top bar is a background request", async () => {
  vi.useRealTimers();
  vi.mocked(fetch).mockImplementation((url, init) => {
    sent.push({ url: String(url), init });
    return Promise.resolve(Response.json({ count: 2, results: [] }));
  });
  render(
    <App
      startData={startData}
      router={makeRouter(createMemoryHistory({ initialEntries: ["/clients"] }))}
    />,
  );
  await screen.findByRole("link", { name: /Attention/ });
  const count = sent.find((call) =>
    call.url.includes("/attention?page_size=1"),
  )!;
  expect(backgroundHeader(count)).toBe("1");
});
