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
/** The server's answer to "am I still signed in?"; each test sets its own. */
let answer: () => Promise<Response>;
const ACTIVITY = "/api/v1/session/activity";
const expired = () =>
  Promise.resolve(
    Response.json(
      { code: "session_expired", detail: "ended" },
      { status: 401 },
    ),
  );
/** Still signed in: the last activity the server counted was this many seconds ago. */
const known = (
  idleFor: number,
  signedInAt = startData.session.signed_in_at,
) => {
  const now = Date.now() / 1000;
  return Response.json({
    ...startData.session,
    signed_in_at: signedInAt,
    last_activity: now - idleFor,
    server_now: now,
  });
};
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
  answer = expired;
  vi.spyOn(globalThis, "fetch").mockImplementation((url, init) => {
    sent.push({ url: String(url), init });
    return String(url).endsWith(ACTIVITY) && init?.method !== "POST"
      ? answer()
      : Promise.resolve(new Response(null, { status: 204 }));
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
const calls = () => sent.filter((call) => call.url.endsWith(ACTIVITY));
const pings = () => calls().filter((call) => call.init?.method === "POST");
const questions = () => calls().filter((call) => call.init?.method !== "POST");
const backgroundHeader = (call: { init?: RequestInit }) =>
  (call.init?.headers as Record<string, string> | undefined)?.[
    "X-SHISO-Background"
  ];
const stay = () =>
  act(async () => {
    screen.getByRole("button", { name: "Stay signed in" }).click();
  });
/** An answer that comes when the test says so. */
function hold() {
  let settle!: (response: Response) => void;
  let fail!: (error: Error) => void;
  answer = () =>
    new Promise((resolve, reject) => {
      settle = resolve;
      fail = reject;
    });
  return {
    settle: (response: Response) => act(async () => settle(response)),
    fail: () => act(async () => fail(new TypeError("Failed to fetch"))),
  };
}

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
  expect(document.activeElement).toBe(
    screen.getByRole("button", { name: "Stay signed in" }),
  );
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
  await pass(30);
  expect(go).toHaveBeenCalledTimes(1);
  expect(questions()).toHaveLength(1);
});

it("at the limit the server still knows the person: the dialog counts what is left", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  answer = () => Promise.resolve(known(3600 - 45));
  mount();
  await pass(3600);
  expect(questions()).toHaveLength(1);
  expect(backgroundHeader(questions()[0]!)).toBe("1");
  expect(go).not.toHaveBeenCalled();
  expect(warning()!.textContent).toContain("in 0:45 because");
  await pass(44);
  expect(warning()!.textContent).toContain("in 0:01 because");
  expect(questions()).toHaveLength(1); // one question for each end
  answer = expired;
  await pass(1);
  expect(questions()).toHaveLength(2);
  expect(go).toHaveBeenCalledTimes(1);
});

it("a session another tab has ended goes to sign-in, once", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  answer = () =>
    Promise.resolve(
      Response.json({ detail: "Not signed in." }, { status: 403 }),
    );
  mount();
  await pass(3600 + 30);
  expect(questions()).toHaveLength(1);
  expect(go).toHaveBeenCalledTimes(1);
});

it("a network error at the limit goes to sign-in", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  const server = hold();
  mount();
  await pass(3600);
  expect(go).not.toHaveBeenCalled(); // the server is asked first
  await server.fail();
  await pass(30);
  expect(questions()).toHaveLength(1);
  expect(go).toHaveBeenCalledTimes(1);
});

it("another person's session in this browser does not keep the page open", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  answer = () => Promise.resolve(known(10, startData.session.signed_in_at + 9));
  mount();
  await pass(3600);
  expect(go).toHaveBeenCalledTimes(1);
  await pass(60);
  expect(questions()).toHaveLength(1);
});

it("a key pressed after the limit, before the page noticed, is no activity", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  hold();
  mount();
  vi.setSystemTime(START + 7200_000); // the computer slept
  await type("x");
  expect(questions()).toHaveLength(1);
  expect(pings()).toHaveLength(0);
  await pass(10);
  expect(go).toHaveBeenCalledTimes(1);
});

it("no answer in ten seconds goes to sign-in, with one question at a time", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  hold();
  mount();
  await pass(3600 + 9);
  expect(questions()).toHaveLength(1);
  expect(warning()!.textContent).toContain("in 0:01 because"); // never 0:00
  expect(go).not.toHaveBeenCalled();
  await pass(1);
  expect(go).toHaveBeenCalledTimes(1);
});

it.each([
  ["an older time", (s: ReturnType<typeof hold>) => s.settle(known(3590))],
  ["a network error", (s: ReturnType<typeof hold>) => s.fail()],
  [
    "a server error",
    (s: ReturnType<typeof hold>) =>
      s.settle(new Response("Bad gateway", { status: 502 })),
  ],
  ["silence", () => pass(10)],
])(
  "Stay signed in during the question counts, whatever comes later: %s",
  async (_, end) => {
    const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
    const server = hold();
    mount();
    await pass(3600);
    expect(questions()).toHaveLength(1);
    await stay();
    expect(pings()).toHaveLength(1);
    expect(warning()).toBeNull();
    await end(server);
    await pass(60);
    expect(go).not.toHaveBeenCalled();
    expect(warning()).toBeNull();
    answer = expired;
    await pass(3600);
    expect(questions()).toHaveLength(2); // and the next end is asked about again
    expect(go).toHaveBeenCalledTimes(1);
  },
);

it("Stay signed in during the question does not undo a refusal", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  const server = hold();
  mount();
  await pass(3600);
  await stay();
  await server.settle(
    Response.json(
      { code: "not_signed_in", detail: "Not signed in." },
      { status: 403 },
    ),
  );
  await pass(30);
  expect(go).toHaveBeenCalledTimes(1);
});

/** Types until the sign-in reaches its maximum length, so only that limit ends it. */
async function reachMaximum() {
  const { idle_seconds, max_seconds } = startData.session;
  const step = idle_seconds - 200;
  for (let at = 0; at < max_seconds; at += step) {
    await type("x");
    await pass(Math.min(step, max_seconds - at));
  }
}

it("at the maximum length the server is asked too, and typing adds no time", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  answer = () => {
    // the server's clock is five seconds behind
    vi.setSystemTime(Date.now() - 5000);
    return Promise.resolve(known(10));
  };
  mount();
  await reachMaximum();
  expect(questions()).toHaveLength(1);
  expect(go).not.toHaveBeenCalled();
  answer = expired;
  await type("x");
  await pass(4);
  expect(go).not.toHaveBeenCalled();
  await pass(1);
  expect(questions()).toHaveLength(2);
  expect(go).toHaveBeenCalledTimes(1);
});

it("at the maximum length no answer ends at sign-in, even while typing", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  const server = hold();
  mount();
  await reachMaximum();
  await type("x");
  expect(go).not.toHaveBeenCalled();
  await server.fail();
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

const focus = () =>
  act(async () => {
    window.dispatchEvent(new Event("focus"));
  });

it("asks for its sign-in when the window gets the focus, at most once a second", async () => {
  answer = () => Promise.resolve(known(0));
  const view = mount();
  await pass(10);
  await focus();
  expect(questions()).toHaveLength(1);
  await focus();
  expect(questions()).toHaveLength(1);
  await pass(1);
  await focus();
  expect(questions()).toHaveLength(2);
  view.unmount();
  await pass(2);
  await focus();
  expect(questions()).toHaveLength(2);
});

const coded = (status: number, code: string) => () =>
  Response.json({ code, detail: "ended" }, { status });
/** The page asks once, well inside its own time, and later has reason to ask again. */
async function askTwice(response: () => Response) {
  answer = () => Promise.resolve(response());
  mount();
  await pass(10);
  await act(async () => signIn.check());
  await pass(2);
  await act(async () => signIn.check());
}

it.each([
  ["a 401", () => new Response(null, { status: 401 }), 1],
  ["a 401, session_expired", coded(401, "session_expired"), 1],
  ["a 403, session_expired", coded(403, "session_expired"), 1],
  ["a 403, not_signed_in", coded(403, "not_signed_in"), 1],
  // where it leads is loaded once for the whole document, so it is not counted here
  ["a 403, two_step_required", coded(403, "two_step_required"), undefined],
])("SHISO's own word ends the page: %s", async (_, response, goes) => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  await askTwice(response);
  expect(questions()).toHaveLength(1); // an ended page asks no more
  if (goes !== undefined) expect(go).toHaveBeenCalledTimes(goes);
});

it.each([
  [
    "a proxy's 403 page",
    () =>
      new Response("<h1>Forbidden</h1>", {
        status: 403,
        headers: { "Content-Type": "text/html" },
      }),
  ],
  ["a 403 with another code", coded(403, "blocked")],
  ["a 429", () => new Response("Too many requests", { status: 429 })],
  ["a 502", () => new Response("Bad gateway", { status: 502 })],
])("counts as no answer, and the page stays: %s", async (_, response) => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  await askTwice(response);
  expect(go).not.toHaveBeenCalled();
  expect(questions()).toHaveLength(2);
});
