import {
  createElement,
  useLayoutEffect,
  useState,
  type ComponentType,
} from "react";
import { CancelledError } from "@tanstack/react-query";
import {
  ApiError,
  NOT_SIGNED_IN,
  SESSION_EXPIRED,
  refusalCode,
  TWO_STEP_REQUIRED,
} from "../api/client";
import {
  hold,
  NetworkError,
  onRecovered,
  probe,
  reportOffline,
} from "../api/connection";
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

/** The browser could not fetch a part of the app itself (Chrome, Firefox, Safari, Vite's CSS). */
export const isMissingCode = (error: unknown) =>
  error instanceof Error &&
  /dynamically imported module|module script failed|Unable to preload/i.test(
    error.message,
  );

/** A chunk remembered once it is in: asked again, it answers at once (a thenable that calls back
 * synchronously), so `lazy` draws it without an empty Suspense fallback, which React then holds
 * for about 300 ms. */
export function kept<T>(load: () => Promise<T>) {
  let arrived: { module: T } | undefined;
  return (): Promise<T> =>
    arrived
      ? ({
          then: (done: (module: T) => void) => done(arrived!.module),
        } as Promise<T>)
      : load().then((module) => {
          arrived = { module };
          return module;
        });
}

/** Every part drawn inside a page loads through this (`lazy(later(…))`): while the server is away
 * it stays pending, so what stands on the screen stays, and asks again when the connection is back.
 * Code that is gone while the server answers fails as before, after one more try: the server may
 * have come back between the failed fetch and the question. */
export const later =
  <T>(load: () => Promise<T>) =>
  (): Promise<T> => {
    const from = document.activeElement; // where the press was made
    const first = load();
    // A module already in answers at once, with no real promise (`kept`):
    // passed on as it is, or `lazy` would draw an empty frame for it.
    return first instanceof Promise ? waited(load, first, from) : first;
  };

async function waited<T>(
  load: () => Promise<T>,
  attempt: Promise<T>,
  from: Element | null,
) {
  let again = false;
  let away = false;
  for (;;) {
    try {
      const module = await attempt;
      return away ? notOverWriting(module, from) : module;
    } catch (error) {
      if (!isMissingCode(error)) throw error;
      if (await probe()) {
        if (again) throw error;
        again = true;
        attempt = away ? hold(load()) : load();
      } else {
        again = false;
        away = true;
        reportOffline();
        // held until the part is in, not only until the server is back: the badge says so
        attempt = hold(recovered().then(load));
      }
    }
  }
}

const recovered = () =>
  new Promise<void>((done) => {
    const stop = onRecovered(() => {
      stop();
      done();
    });
  });

export const writable = (element: Element | null) =>
  !!element?.matches(
    'textarea, [contenteditable="true"], input:not([type="checkbox"], [type="radio"], [type="button"], [type="submit"])',
  );

/** A window that was waited for does not open over writing: when its code arrives and the person
 * writes in another field than the one the press was made in, it is closed instead of drawn, as
 * Ctrl+K closes when the person goes elsewhere. A window is a part with a `close` prop. */
function notOverWriting<T>(module: T, from: Element | null): T {
  const Part = (module as { default?: unknown }).default;
  let over = document.activeElement;
  if (typeof Part !== "function" || over === from || !writable(over))
    return module;
  function Waited(props: { close?: () => void }) {
    const [dropped] = useState(
      () => !!props.close && document.activeElement === over,
    );
    useLayoutEffect(() => {
      over = null; // the next press opens
      if (dropped) props.close!();
    }, []); // eslint-disable-line react-hooks/exhaustive-deps
    return dropped
      ? null
      : createElement(Part as ComponentType<typeof props>, props);
  }
  return { ...module, default: Waited };
}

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
    // The sign-in or set-up page is on its way (api/client.ts).
    const code = refusalCode(error.detail);
    if (
      code === SESSION_EXPIRED ||
      code === NOT_SIGNED_IN ||
      code === TWO_STEP_REQUIRED
    )
      return "signin";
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
  // Without a connection it is the banner's to say; with one it is a fault like any other.
  if (isMissingCode(error)) {
    void probe().then((up) => {
      if (up) showErrorDialog(dialogInfo(error, "full"));
      else reportOffline();
    });
    return "banner";
  }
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
