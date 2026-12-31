/** A 401 from the bus is a hint: the page's own session check alone decides whether it leaves. */
import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { signIn } from "../../api/client";
import { SessionTimeout } from "../../components/SessionTimeout";
import { createServices, ServicesContext } from "../../lib/services";
import { startData } from "../../test-data";
import { follow } from "./live";

const START = startData.session.server_now * 1000;
/** What the server says to "am I still signed in?". */
let session: () => Promise<Response>;
/** The status of the bus's next answers; after them it answers that nothing changed. */
let bus: number[];
let polls: number;
let checks: number;
let page: AbortController;
let seen: DocumentVisibilityState;
const alive =
  (signedInAt = startData.session.signed_in_at) =>
  () => {
    const now = Date.now() / 1000;
    return Promise.resolve(
      Response.json({
        ...startData.session,
        signed_in_at: signedInAt,
        last_activity: now,
        server_now: now,
      }),
    );
  };
const gone = () =>
  Promise.resolve(Response.json({ code: "not_signed_in" }, { status: 403 }));

beforeEach(() => {
  vi.useFakeTimers({ now: START });
  [bus, polls, checks, seen] = [[], 0, 0, "visible"];
  page = new AbortController();
  session = alive();
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => seen);
  vi.spyOn(globalThis, "fetch").mockImplementation((url) => {
    if (!String(url).startsWith("/api/v1/bus")) {
      checks += 1;
      return session();
    }
    polls += 1;
    const status = bus.shift();
    if (status) return Promise.resolve(new Response("{}", { status }));
    return new Promise(() => {});
  });
});
afterEach(() => {
  page.abort();
  signIn.signingOutUntil = 0;
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const pass = (seconds: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(seconds * 1000);
  });
function mount() {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  render(
    <ServicesContext.Provider value={createServices(startData)}>
      <SessionTimeout signOut={() => {}} />
    </ServicesContext.Provider>,
  );
  return go;
}
const front = (state: DocumentVisibilityState) =>
  act(async () => {
    seen = state;
    document.dispatchEvent(new Event("visibilitychange"));
  });

it("stays on a 401 while the session lives, and goes on polling", async () => {
  const go = mount();
  bus = [401]; // as after a password change in another window
  void follow(page.signal, vi.fn());
  await pass(5);
  expect(checks).toBe(1);
  expect(polls).toBe(2);
  expect(go).not.toHaveBeenCalled();
});

it("leaves when the check is refused: signed out elsewhere", async () => {
  const go = mount();
  session = gone;
  bus = [401];
  void follow(page.signal, vi.fn());
  await pass(5);
  expect(go).toHaveBeenCalledTimes(1);
  expect(go).toHaveBeenCalledWith(signIn.href());
});

it("signs nobody out when the check gets no answer", async () => {
  const go = mount();
  session = () => Promise.reject(new TypeError("down"));
  bus = [401];
  void follow(page.signal, vi.fn());
  await pass(30);
  expect(checks).toBeGreaterThan(0);
  expect(go).not.toHaveBeenCalled();
});

it("asks when the tab comes to the front, and leaves on another sign-in", async () => {
  const go = mount();
  await front("hidden");
  expect(checks).toBe(0);
  await front("visible");
  await pass(2);
  expect(checks).toBe(1);
  expect(go).not.toHaveBeenCalled();
  session = alive(startData.session.signed_in_at + 60);
  await front("visible");
  await pass(0);
  expect(go).toHaveBeenCalledTimes(1);
});

it("asks at most once a second", async () => {
  mount();
  await front("visible");
  await front("visible");
  await front("visible");
  expect(checks).toBe(1);
});

it("leaves a Sign out to finish, and hears of a sign-out elsewhere after Stay", async () => {
  const go = mount();
  signIn.signingOutUntil = Date.now() + 60_000;
  session = gone;
  bus = Array(20).fill(401);
  void follow(page.signal, vi.fn());
  await pass(59);
  expect(go).not.toHaveBeenCalled();
  await pass(120); // still here, so the person stayed; the bus is still asking
  expect(go).toHaveBeenCalledTimes(1);
});
