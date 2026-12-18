import { afterEach, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { CancelledError } from "@tanstack/react-query";
import { ApiError, readJSON, WriteError } from "../api/client";
import { NetworkError, isNetworkError } from "../api/connection";
import { ErrorBoundary } from "./ErrorBoundary";
import { ErrorDialogHost } from "./ErrorDialog";
import { errorTitle, RequestState } from "./views/RequestState";
import { actions } from "./views/ActionButton";
import type { Services } from "../lib/services";
import {
  closeErrorDialog,
  currentErrorDialog,
  detailsText,
} from "../lib/error-dialog";
import {
  dialogInfo,
  isNoise,
  reportError,
  routeError,
  serverErrorBody,
} from "../lib/error-routing";

afterEach(() => {
  closeErrorDialog();
  vi.unstubAllGlobals();
});

const full = {
  error_id: "abc123",
  detail: "Something broke on our side.",
  traceback: "Traceback (most recent call last):\nValueError: boom",
  occurred_at: "2026-11-09T10:00:00Z",
  method: "PATCH",
  path: "/api/v1/models/tenancy.client/1",
  status: 500,
  version: "0.1.0",
};

it("keeps the parsed body on ApiError and WriteError, with the same messages as before", () => {
  expect(new ApiError(500, full).detail).toBe(full);
  expect(new WriteError(400, { name: ["x"] }).detail).toEqual({ name: ["x"] });
  expect(new ApiError(404).message).toContain("cannot find");
  expect(new WriteError(400, {}).message).toBe(
    "Could not save your changes. Review the messages below.",
  );
  expect(errorTitle(new ApiError(404))).toBe("Not found");
  expect(errorTitle(new ApiError(403))).toBe("Not allowed");
  expect(errorTitle(new ApiError(500))).toBe("Could not load this page");
  expect(isNetworkError(new NetworkError())).toBe(true);
  expect(isNetworkError(new TypeError("Failed to fetch"))).toBe(true);
  expect(isNetworkError(new ApiError(500))).toBe(false);
});

it("reads the server error body from a failed request", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(full), { status: 500 })),
  );
  const error = await readJSON("/api/v1/models/tenancy.client/").catch(
    (e: unknown) => e,
  );
  expect(error).toBeInstanceOf(ApiError);
  expect(serverErrorBody(error)).toEqual(full);
});

it("shows every field for a signed-in person and only the ID for a token payload", () => {
  const info = dialogInfo(new ApiError(500, full), "full");
  expect(info.title).toBe("Something went wrong");
  expect(info.errorId).toBe("abc123");
  expect(info.trace).toContain("ValueError: boom");
  expect(info.facts.map((fact) => fact.label)).toEqual([
    "Time",
    "Page",
    "Request",
    "Status",
    "Version",
  ]);
  expect(detailsText(info)).toContain("Error ID: abc123");
  expect(detailsText(info)).toContain(
    "Request: PATCH /api/v1/models/tenancy.client/1",
  );
  const bare = dialogInfo(
    new ApiError(500, { error_id: "tok1", detail: "Server problem." }),
    "full",
  );
  expect(bare).toMatchObject({ errorId: "tok1", message: "Server problem." });
  expect(bare.facts).toEqual([]);
  expect(bare.trace).toBeUndefined();
  const none = dialogInfo(new ApiError(502, null), "full");
  expect(none.errorId).toBeUndefined();
});

it("routes each error to one place", () => {
  const field = new WriteError(400, { name: ["Required."] });
  const refusal = new WriteError(400, { detail: "Not now." });
  expect(routeError(new NetworkError())).toBe("banner");
  expect(routeError(new ApiError(401))).toBe("signin");
  expect(routeError(new ApiError(500), { query: true })).toBe("inline");
  expect(routeError(new ApiError(404), { query: true })).toBe("inline");
  expect(routeError(field, { fields: true })).toBe("fields");
  expect(routeError(field)).toBe("message");
  expect(routeError(refusal, { fields: true })).toBe("message");
  expect(routeError(new WriteError(403, { detail: "No." }))).toBe("message");
  expect(routeError(new WriteError(409, { detail: "Busy." }))).toBe("message");
  expect(routeError(new WriteError(500, full))).toBe("full");
  expect(routeError(new Error("render"))).toBe("full");
  expect(routeError(new TypeError("x is undefined"))).toBe("full");
});

it("never treats a cancelled request or a skipped transition as an error", () => {
  const abort = new DOMException("Aborted", "AbortError");
  const skipped = new DOMException("Transition was skipped", "AbortError");
  const invalid = new DOMException(
    "Transition was aborted because of invalid state",
    "InvalidStateError",
  );
  for (const noise of [abort, skipped, invalid, new CancelledError()])
    expect(isNoise(noise)).toBe(true);
  expect(isNoise(new DOMException("Nope", "InvalidStateError"))).toBe(false);
  expect(isNoise(new Error("boom"))).toBe(false);
  expect(reportError(abort)).toBe("ignore");
  expect(reportError(new CancelledError())).toBe("ignore");
  expect(currentErrorDialog()).toBeNull();
});

it("shows a plain refusal without technical details, and one dialog at a time", async () => {
  render(<ErrorDialogHost />);
  reportError(new WriteError(403, { detail: "Only an owner may do this." }));
  const refusal = await screen.findByRole("dialog", { name: "Not allowed" });
  expect(refusal.textContent).toContain("Only an owner may do this.");
  expect(screen.queryByText("See technical details")).toBeNull();
  reportError(new WriteError(500, full));
  expect(await screen.findAllByRole("dialog")).toHaveLength(1);
  expect(
    screen.getByRole("dialog", { name: "Something went wrong" }).textContent,
  ).toContain("abc123");
});

it("shows a throwing child as the boundary, never a blank page, and opens the dialog with the stack", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  function Broken(): never {
    throw new Error("render exploded");
  }
  render(
    <>
      <ErrorBoundary>
        <Broken />
      </ErrorBoundary>
      <ErrorDialogHost />
    </>,
  );
  expect(
    await screen.findByRole("heading", {
      name: "This page did not load",
      hidden: true,
    }),
  ).toBeTruthy();
  const dialog = await screen.findByRole("dialog", {
    name: "Something went wrong",
  });
  expect(currentErrorDialog()?.trace).toContain("render exploded");
  expect(dialog.textContent).toContain("technical details");
});

it("names the error ID of a crash shown inline, and nothing for a refusal", () => {
  const { rerender } = render(
    <RequestState
      label="clients"
      retry={() => {}}
      error={new ApiError(500, full)}
    />,
  );
  expect(screen.getByRole("alert").textContent).toContain("Error ID abc123");
  rerender(
    <RequestState label="clients" retry={() => {}} error={new ApiError(403)} />,
  );
  expect(screen.getByRole("alert").textContent).not.toContain("Error ID");
});

it("keeps an action refusal's status: a 409 is a plain refusal, a 500 brings its ID", async () => {
  const answer = (status: number, error: unknown) =>
    ({
      api: { POST: async () => ({ response: { ok: false, status }, error }) },
    }) as unknown as Services;
  const record = { id: 1, plan_revision: 2 };
  const conflict = await actions.get("retry")!(
    record,
    answer(409, { detail: "stale" }),
  ).catch((e: unknown) => e);
  expect(routeError(conflict)).toBe("message");
  expect(dialogInfo(conflict, "message").message).toBe(
    "Could not retry this operation. Refresh and try again.",
  );
  const crash = await actions.get("scan")!(record, answer(500, full)).catch(
    (e: unknown) => e,
  );
  expect(routeError(crash)).toBe("full");
  expect(dialogInfo(crash, "full").errorId).toBe("abc123");
});
