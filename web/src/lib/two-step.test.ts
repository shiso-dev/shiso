// TS2 E3: a gated answer loads the set-up page, once, and is never shown as "Not allowed".
import { afterEach, expect, it, vi } from "vitest";
import { ApiError, readJSON, signIn, writeJSON } from "../api/client";
import { routeError } from "./error-routing";

const REFUSED = {
  code: "two_step_required",
  detail: "MFA enrolment required.",
};

afterEach(() => vi.unstubAllGlobals());

it("loads the set-up page once, however many requests are refused", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(REFUSED), { status: 403 })),
  );
  const errors = await Promise.all(
    [
      readJSON("/api/v1/roles"),
      readJSON("/api/v1/roles"),
      writeJSON("/api/v1/roles", "POST", "t", {}),
    ].map((request) => request.catch((error: unknown) => error)),
  );
  expect(go.mock.calls).toEqual([["/accounts/2fa/totp/activate/"]]);
  for (const error of errors)
    for (const where of [{}, { query: true }])
      expect(routeError(error, where)).toBe("signin");
});

it("sends somebody who is no longer signed in to sign-in and back", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  window.history.pushState({}, "", "/projects/1?tab=x");
  const gone = { code: "not_signed_in", detail: "No credentials." };
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(gone), { status: 403 })),
  );
  const error = await readJSON("/api/v1/roles").catch((e: unknown) => e);
  expect(go).toHaveBeenLastCalledWith(
    "/accounts/login/?next=%2Fprojects%2F1%3Ftab%3Dx",
  );
  expect(routeError(error, { query: true })).toBe("signin");
  window.history.pushState({}, "", "/");
});

it("leaves the page to the person's own Sign out", async () => {
  const go = vi.spyOn(signIn, "go").mockImplementation(() => {});
  go.mockClear();
  signIn.signOutStarted();
  const gone = { code: "not_signed_in" };
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(gone), { status: 403 })),
  );
  await readJSON("/api/v1/roles").catch(() => {});
  expect(go).not.toHaveBeenCalled();
  signIn.signingOutUntil = 0;
});

it("takes the wanted page to set-up", async () => {
  vi.resetModules(); // set-up is loaded once for each page load
  const fresh = await import("../api/client");
  const go = vi.spyOn(fresh.signIn, "go").mockImplementation(() => {});
  window.history.pushState({}, "", "/projects/1");
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(REFUSED), { status: 403 })),
  );
  await fresh.readJSON("/api/v1/roles").catch(() => {});
  expect(go.mock.calls).toEqual([
    ["/accounts/2fa/totp/activate/?next=%2Fprojects%2F1"],
  ]);
  window.history.pushState({}, "", "/");
});

it("shows every other refusal as before", () => {
  const error = new ApiError(403, { detail: "Permission denied." });
  expect(routeError(error)).toBe("message");
  expect(routeError(error, { query: true })).toBe("inline");
});
