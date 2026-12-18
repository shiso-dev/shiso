import type { StartData } from "../api/start-data";

/** The warning opens this long before the idle limit, the sign-in notice this long before the
 * maximum length, and activity is reported at most this often (decision 0123). Each is capped
 * by a fraction of its limit so a limit shortened for a test still leaves room for them. */
const WARN_MS = 120_000;
const NOTICE_MS = 300_000;
const PING_MS = 60_000;
const CHANNEL = "shiso-session-activity";

/** What the browser believes about its session, on the browser's own clock. The server decides;
 * this only says when to warn. */
export class SessionClock {
  readonly idleMs: number;
  readonly warnMs: number;
  readonly noticeMs: number;
  readonly pingMs: number;
  readonly endsAt: number;
  lastActivity: number;

  constructor(session: StartData["session"], now = Date.now()) {
    const skew = now - session.server_now * 1000;
    this.idleMs = session.idle_seconds * 1000;
    const maxMs = session.max_seconds * 1000;
    this.warnMs = Math.min(WARN_MS, this.idleMs / 2);
    this.pingMs = Math.min(PING_MS, this.idleMs / 4);
    this.noticeMs = Math.min(NOTICE_MS, maxMs / 2);
    this.endsAt = session.signed_in_at * 1000 + skew + maxMs;
    this.lastActivity = session.last_activity * 1000 + skew;
  }
  touch(at: number) {
    this.lastActivity = Math.max(this.lastActivity, at);
  }
  idleLeft(now: number) {
    return this.lastActivity + this.idleMs - now;
  }
  maxLeft(now: number) {
    return this.endsAt - now;
  }
}

export interface ActivityChannel {
  post: (at: number) => void;
  close: () => void;
}
/** Tabs share their last activity: BroadcastChannel where there is one, else localStorage. */
export function shareActivity(heard: (at: number) => void): ActivityChannel {
  if (typeof BroadcastChannel !== "undefined") {
    const channel = new BroadcastChannel(CHANNEL);
    channel.onmessage = (event: MessageEvent<unknown>) => {
      if (typeof event.data === "number") heard(event.data);
    };
    return {
      post: (at) => channel.postMessage(at),
      close: () => channel.close(),
    };
  }
  const listener = (event: StorageEvent) => {
    if (event.key === CHANNEL && event.newValue) heard(Number(event.newValue));
  };
  window.addEventListener("storage", listener);
  return {
    post: (at) => {
      try {
        localStorage.setItem(CHANNEL, String(at));
      } catch {
        /* Private mode: the other tabs fall back to their own pings. */
      }
    },
    close: () => window.removeEventListener("storage", listener),
  };
}

/** "2:00" for 120 seconds. */
export const countdown = (seconds: number) =>
  `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
