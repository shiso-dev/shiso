/** When the session ends by itself the page leaves without the browser's question, whatever a
 * link, a token, a message or a form would lose (decision 0123). */
import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { readJSON, signIn } from "../api/client";
import { createServices, ServicesContext } from "../lib/services";
import { warnBeforeUnload } from "../lib/unsaved";
import { startData } from "../test-data";
import { SessionTimeout } from "./SessionTimeout";

const expired = () =>
  Promise.resolve(Response.json({ code: "session_expired" }, { status: 401 }));
/** Whether the browser would ask before this page is left. */
const asks = () =>
  !window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
let release: () => void;
/** `asks()` at the moment the page is told to load sign-in. */
let askedOnLeaving: boolean[];

beforeEach(() => {
  askedOnLeaving = [];
  window.layerLeave = (load) => {
    load();
    askedOnLeaving.push(asks());
  };
  release = warnBeforeUnload(() => true);
  vi.spyOn(console, "error").mockImplementation(() => {}); // jsdom loads no page
  vi.spyOn(globalThis, "fetch").mockImplementation(expired);
});
afterEach(() => {
  release();
  signIn.ended = false;
  window.layerLeave = undefined;
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it("asks while the session lasts", () => {
  expect(asks()).toBe(true);
});

it("leaves without asking on session_expired", async () => {
  await expect(readJSON("/api/v1/clients")).rejects.toThrow();
  expect(askedOnLeaving).toEqual([false]);
});

it("leaves without asking at the idle limit", async () => {
  vi.useFakeTimers({ now: startData.session.server_now * 1000 });
  const services = createServices(startData);
  render(
    <ServicesContext.Provider value={services}>
      <SessionTimeout signOut={() => {}} />
    </ServicesContext.Provider>,
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3600_000);
  });
  expect(askedOnLeaving).toEqual([false]);
});

it("Sign out in the warning leaves without a second question, having named the loss", async () => {
  vi.useFakeTimers({ now: startData.session.server_now * 1000 });
  const signOut = vi.fn(() => expect(asks()).toBe(false));
  render(
    <ServicesContext.Provider value={createServices(startData)}>
      <SessionTimeout signOut={signOut} />
    </ServicesContext.Provider>,
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync((3600 - 100) * 1000);
  });
  // what `release` holds is a shown link or a half-written message: no changed form
  expect(screen.getByRole("dialog").textContent).toContain(
    "Unsaved changes will be lost.",
  );
  await act(async () => {
    screen.getByRole("button", { name: "Sign out" }).click();
  });
  expect(signOut).toHaveBeenCalledTimes(1);
});
