import { CancelledError } from "@tanstack/react-query";
import { ApiError } from "../api/client";
import { NetworkError } from "../api/connection";
import { formErrors } from "./form-errors";
import {
  FULL_TITLE,
  showErrorDialog,
  type ErrorDialogInfo,
  type ServerErrorBody,
} from "./error-dialog";

/** Where an error is shown. One error, one place (U5r2b2b):
 * - signin: the server ended the session; api/client.ts is already sending the person to sign in
 * - banner: no answer at all; the shell's connection banner says it
 * - inline: a query that cannot load; the block's own RequestState says it
 * - fields: a 400 with field errors; the form shows them
 * - message: any other refusal (400, 403, 404, 409...) from an action or a save: plain dialog
 * - full: a server crash (5xx) or a front-end error: the full dialog
 * - ignore: noise that is not an error (a cancelled or aborted request, a skipped transition) */
export type ErrorRoute =
  "signin" | "banner" | "inline" | "fields" | "message" | "full" | "ignore";

/** A request that was cancelled on purpose (a navigation, a query that was superseded) and a
 * view transition that a second click skipped (decision 0131, point 5). */
export function isNoise(error: unknown) {
  if (error instanceof CancelledError) return true;
  const name = (error as { name?: unknown } | null)?.name;
  if (name === "AbortError") return true;
  return (
    name === "InvalidStateError" &&
    /transition/i.test(String((error as Error).message))
  );
}

/** A body the form can show on its fields: an object with at least one key besides `detail`. */
const fieldShaped = (body: unknown) =>
  !!body &&
  typeof body === "object" &&
  !Array.isArray(body) &&
  Object.keys(body).some((key) => key !== "detail");

interface Where {
  /** The error came from a query, whose block shows it. */
  query?: boolean;
  /** The caller has fields to put a 400 on; without them a 400 is a refusal. */
  fields?: boolean;
}

export function routeError(error: unknown, where: Where = {}): ErrorRoute {
  if (isNoise(error)) return "ignore";
  if (error instanceof NetworkError) return "banner";
  if (error instanceof ApiError) {
    if (error.status === 401) return "signin";
    if (where.query) return "inline";
    if (error.status >= 500) return "full";
    if (error.status === 400 && where.fields && fieldShaped(error.detail))
      return "fields";
    return "message";
  }
  return "full";
}

/** The parsed server-error payload of a 5xx, or null for any other body. */
export function serverErrorBody(error: unknown): ServerErrorBody | null {
  const body = error instanceof ApiError ? error.detail : null;
  return body &&
    typeof body === "object" &&
    typeof (body as ServerErrorBody).error_id === "string"
    ? (body as ServerErrorBody)
    : null;
}

const refusalTitle = (status: number) =>
  status === 403 ? "Not allowed" : "Could not do that";

/** The server's own words for a refusal: `detail`, else the messages of the body. */
function refusalMessage(error: ApiError) {
  const body = error.detail;
  if (typeof body === "string" && body) return body;
  if (body && typeof body === "object") {
    const text = formErrors(body, new Set()).alert.join(" ");
    if (text) return text;
  }
  return error.status === 403
    ? "You are not allowed to do this. Ask an administrator."
    : error.status === 404
      ? error.message
      : "The server did not accept this. Try again.";
}

const page = () => window.location.pathname + window.location.search;

export function dialogInfo(
  error: unknown,
  route: "message" | "full",
): ErrorDialogInfo {
  if (route === "message")
    return {
      kind: "message",
      title: refusalTitle((error as ApiError).status),
      message: refusalMessage(error as ApiError),
      facts: [],
    };
  if (error instanceof ApiError) {
    // A person gets the whole payload; a token or an anonymous caller only the ID and the line.
    const body = serverErrorBody(error);
    const facts: ErrorDialogInfo["facts"] = [];
    if (body?.occurred_at)
      facts.push({ label: "Time", value: body.occurred_at });
    if (body?.traceback || body?.occurred_at)
      facts.push({ label: "Page", value: page() });
    if (body?.method || body?.path)
      facts.push({
        label: "Request",
        value: [body.method, body.path].filter(Boolean).join(" "),
      });
    if (body?.status)
      facts.push({ label: "Status", value: String(body.status) });
    if (body?.version) facts.push({ label: "Version", value: body.version });
    return {
      kind: "full",
      title: FULL_TITLE,
      message:
        body?.detail ?? "The server hit a problem. Try again in a moment.",
      errorId: body?.error_id,
      facts,
      trace: body?.traceback || undefined,
    };
  }
  // A front-end error: the stack of the exception that was thrown.
  const failure = error instanceof Error ? error : new Error(String(error));
  return {
    kind: "full",
    title: FULL_TITLE,
    message:
      "The app hit a problem it could not recover from. Reload the page, or go back.",
    facts: [
      { label: "Time", value: new Date().toISOString() },
      { label: "Page", value: page() },
    ],
    trace: failure.stack || `${failure.name}: ${failure.message}`,
  };
}

/** The one door every error goes through. Opens the dialog for a refusal or a crash and tells
 * the caller where the error went: a caller that keeps field errors goes on when it is "fields",
 * and a caller with its own banner or block stays quiet. */
export function reportError(error: unknown, where: Where = {}): ErrorRoute {
  const route = routeError(error, where);
  if (route === "message" || route === "full")
    showErrorDialog(dialogInfo(error, route));
  return route;
}

/** Errors nobody caught: a promise that rejected without a handler. */
export function installErrorHandlers() {
  window.addEventListener("unhandledrejection", (event) => {
    if (reportError(event.reason) === "ignore") event.preventDefault();
  });
}
