import createClient from "openapi-fetch";
import { reachable } from "./connection";
import type { paths } from "./schema";

/** The code of a 403 for a person who must first set up two-step sign-in. */
export const TWO_STEP_REQUIRED = "two_step_required";
/** The code of a 403 for a request of nobody signed in: the session was ended elsewhere. */
export const NOT_SIGNED_IN = "not_signed_in";
/** The code of a refusal of a session the server has ended. */
export const SESSION_EXPIRED = "session_expired";
const TWO_STEP_SET_UP = "/accounts/2fa/totp/activate/";

/** The `code` of a coded refusal, from its parsed body. */
export const refusalCode = (body: unknown) =>
  typeof body === "object" && body !== null
    ? (body as { code?: unknown }).code
    : undefined;

/** A refused request. `detail` is the parsed response body, kept whole: the field errors of a
 * 400, or the server-error payload of a 500 (see lib/error-routing.ts). A WriteError is the
 * same thing with the save wording. */
export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: unknown = null,
    message?: string,
  ) {
    super(
      message ??
        (refusalCode(detail) === TWO_STEP_REQUIRED
          ? "Set up two-step sign-in to go on."
          : status === 404
            ? "We cannot find that. It may not exist, or it may not be part of your access."
            : status === 403
              ? "You are not allowed to open this page. Ask an administrator."
              : "This did not load."),
    );
  }
}

function apiURL(path: string) {
  const url = new URL(path, window.location.origin);
  if (
    url.origin !== window.location.origin ||
    !url.pathname.startsWith("/api/v1/")
  )
    throw new Error("Expected a same-origin product API URL.");
  return url;
}

/** Longer than a sign-out takes; a page still here after it was kept by "Stay". */
const SIGN_OUT_MS = 60_000;

/** Where the person goes when the server ends their session (a seam for tests). */
export const signIn = {
  /** The page is leaving and asks nothing: the session is over, or its warning was answered
   * with Sign out (decision 0123). */
  ended: false,
  /** Until then the person's own Sign out is on its way, and nothing else may take the page. */
  signingOutUntil: 0,
  signOutStarted: () => {
    signIn.signingOutUntil = Date.now() + SIGN_OUT_MS;
  },
  /** Asks whether the session still stands, and leaves if not: SessionTimeout puts its check
   * here, for those who only have a hint. */
  check: () => {},
  go: (href: string) => {
    const load = () => {
      signIn.ended = true;
      window.location.assign(href);
    };
    if (window.layerLeave) window.layerLeave(load);
    else load();
  },
  href: () => `/accounts/login/?${nextHere()}`,
};

/** `next`: this page, to come back to. */
const nextHere = () =>
  new URLSearchParams({
    next: window.location.pathname + window.location.search,
  });

let settingUp = false; // every request is refused: the page is loaded once

/** A 401 or 403 with the code `session_expired` means the server signed the person out (decision
 * 0123): go to sign-in and come back to this route; so does a 403 with `not_signed_in`. A 403
 * with `two_step_required` means the person must set up two-step sign-in: load that page, which
 * opens this route afterwards. Nothing is saved on the way out. */
export async function endSessionOn(response: Response) {
  if (response.status !== 401 && response.status !== 403) return;
  const code = refusalCode(
    await response
      .clone()
      .json()
      .catch(() => null),
  );
  if (
    code === SESSION_EXPIRED ||
    // Not while the person's own Sign out is on its way: it takes the page.
    (response.status === 403 &&
      code === NOT_SIGNED_IN &&
      Date.now() >= signIn.signingOutUntil)
  )
    signIn.go(signIn.href());
  if (code === TWO_STEP_REQUIRED && !settingUp) {
    settingUp = true;
    signIn.go(
      window.location.pathname === "/"
        ? TWO_STEP_SET_UP
        : `${TWO_STEP_SET_UP}?${nextHere()}`,
    );
  }
}

async function read(path: string, init: RequestInit): Promise<Response> {
  const url = apiURL(path);
  const response = await reachable(() =>
    // Not from the HTTP cache: the browser holds back a second equal request while the first
    // hangs, and then Try again would ask the server for nothing.
    fetch(url, {
      cache: "no-store",
      credentials: "same-origin",
      mode: "same-origin",
      ...init,
    }),
  );
  await endSessionOn(response);
  if (!response.ok)
    throw new ApiError(
      response.status,
      await response.json().catch(() => null),
    );
  return response;
}

/** `background` marks a request nobody asked for (a poll, a prefetch): the server checks it for
 * expiry but does not count it as the person being active. */
const BACKGROUND = { "X-SHISO-Background": "1" };

export async function readJSON<T>(
  path: string,
  background = false,
): Promise<T> {
  const response = await read(path, background ? { headers: BACKGROUND } : {});
  return response.json() as Promise<T>;
}

/** A read whose parameters must not be in an address, which logs and error reports keep. It
 * changes nothing, so it carries no Idempotency-Key. */
export const readWithBody = (
  path: string,
  token: string,
  body: unknown,
  background = false,
): Promise<Response> =>
  read(path, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": token,
      ...(background ? BACKGROUND : {}),
    },
    body: JSON.stringify(body),
  });

export class WriteError extends ApiError {
  constructor(status: number, detail: unknown) {
    super(
      status,
      detail,
      "Could not save your changes. Review the messages below.",
    );
  }
}

/** A new Idempotency-Key (decision 0133). One key per intent: a retry of the same intent passes the
 * key it used before (lib/intent.ts), a new click gets a new one. */
export const newIntentKey = () =>
  globalThis.crypto.randomUUID?.() ??
  Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");

export async function writeJSON<T>(
  path: string,
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  token: string,
  body?: unknown,
  key: string = newIntentKey(),
): Promise<T> {
  const response = await reachable(() =>
    fetch(apiURL(path), {
      method,
      credentials: "same-origin",
      mode: "same-origin",
      headers: {
        // a form with files gets its own type, with the boundary, from the browser
        ...(body instanceof FormData
          ? {}
          : { "Content-Type": "application/json" }),
        "X-CSRFToken": token,
        "Idempotency-Key": key,
      },
      // A deferred delete (lib/undo.ts) can be the last request of a closing page: keepalive lets
      // it finish. Only body-less writes, since keepalive bodies are capped at 64 KB.
      keepalive: body === undefined,
      ...(body === undefined
        ? {}
        : { body: body instanceof FormData ? body : JSON.stringify(body) }),
    }),
  );
  await endSessionOn(response);
  const raw = await response.text();
  let data: unknown = raw;
  try {
    data = raw ? JSON.parse(raw) : null;
  } catch {
    /* Plain server errors still reach the alert. */
  }
  if (!response.ok) throw new WriteError(response.status, data);
  return data as T;
}

export function createApiClient(csrfToken: string) {
  const client = createClient<paths>({
    baseUrl: window.location.origin,
    credentials: "same-origin",
    mode: "same-origin",
    headers: { "X-CSRFToken": csrfToken },
    fetch: (request) => reachable(() => fetch(request)),
  });
  client.use({
    // Every mutating request of the typed client carries a key; a caller that is retrying an
    // intent sets its own header and it is kept.
    onRequest: ({ request }) => {
      if (
        !["GET", "HEAD", "OPTIONS"].includes(request.method) &&
        !request.headers.has("Idempotency-Key")
      )
        request.headers.set("Idempotency-Key", newIntentKey());
      return request;
    },
    onResponse: async ({ response }) => {
      await endSessionOn(response);
    },
  });
  return client;
}
