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

it("shows every other refusal as before", () => {
  const error = new ApiError(403, { detail: "Permission denied." });
  expect(routeError(error)).toBe("message");
  expect(routeError(error, { query: true })).toBe("inline");
});
