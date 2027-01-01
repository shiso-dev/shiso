import { useEffect, useRef, useState } from "react";
import { Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";
import {
  ApiError,
  NOT_SIGNED_IN,
  refusalCode,
  SESSION_EXPIRED,
  signIn,
  TWO_STEP_REQUIRED,
} from "../api/client";
import type { StartData } from "../api/start-data";
import { SLOW_REQUEST_MS } from "../lib/limits";
import { useServices } from "../lib/services";
import { countdown, SessionClock, shareActivity } from "../lib/session-timeout";
import { hasUnsaved } from "../lib/unsaved";
import { announce, notify } from "./Toasts";
import { Button } from "./ui/Button";
import { useBackLayer } from "./ui/Popover";
import styles from "./views/Views.module.css";

const ACTIVITY = "/api/v1/session/activity";
const PERSON_EVENTS = ["keydown", "pointerdown", "wheel", "scroll"] as const;
/** SHISO's own words for "not signed in"; the read that meets one goes where it leads. */
const ENDING_CODES: unknown[] = [
  SESSION_EXPIRED,
  NOT_SIGNED_IN,
  TWO_STEP_REQUIRED,
];

/** Warns two minutes before the idle sign-out and reports that the person is typing, clicking or
 * scrolling (decision 0123). The server decides: at the limit this asks it, and goes to sign-in,
 * saving nothing, unless the server still knows the person. */
export function SessionTimeout({ signOut }: { signOut: () => void }) {
  const { startData, data } = useServices();
  const [firstClock] = useState(() => new SessionClock(startData.session));
  const [left, setLeft] = useState<number | null>(null);
  const stay = useRef<() => void>(() => {});

  useEffect(() => {
    let clock = firstClock;
    let asking = false;
    let lastPing = Date.now();
    let lastShared = 0;
    let timer: number | undefined;
    let open = false;
    let notified = false;
    let ended = false;
    let askedAt = 0;
    const channel = shareActivity((at) => {
      clock.touch(at);
      evaluate();
    });
    const evaluate = () => {
      const now = Date.now();
      if (ended) return;
      if (!timeLeft()) {
        if (!asking) void ask();
        return;
      }
      const seconds = Math.ceil(clock.idleLeft(now) / 1000);
      const warn = clock.idleLeft(now) <= clock.warnMs;
      if (warn && !open)
        announce(
          `You'll be signed out in ${countdown(seconds)} because of inactivity.`,
        );
      open = warn;
      setLeft(warn ? seconds : null);
      if (!notified && clock.maxLeft(now) <= clock.noticeMs) {
        notified = true;
        const time = new Date(clock.endsAt).toLocaleTimeString("en-GB", {
          hour: "2-digit",
          minute: "2-digit",
        });
        notify(`Your sign-in ends at ${time}. Save your work.`, "warning");
      }
    };
    const timeLeft = () => {
      const now = Date.now();
      return clock.idleLeft(now) > 0 && clock.maxLeft(now) > 0;
    };
    const ask = async () => {
      asking = true;
      askedAt = Date.now();
      let limit: number | undefined;
      try {
        const times = await Promise.race([
          data.read<StartData["session"]>(ACTIVITY, true),
          new Promise<never>((_, reject) => {
            limit = window.setTimeout(
              () => reject(new Error("No answer.")),
              SLOW_REQUEST_MS,
            );
          }),
        ]);
        if (times.signed_in_at !== startData.session.signed_in_at) {
          // Another sign-in in this browser, maybe another person's: this page is not theirs.
          if (!ended) signIn.go(signIn.href());
          ended = true;
          return;
        }
        const last = clock.lastActivity;
        clock = new SessionClock(times);
        clock.touch(last); // what the person did while the question ran
      } catch (error) {
        // Only SHISO's own word: a proxy's 403 page or a 429 is no answer.
        const refused =
          error instanceof ApiError &&
          (error.status === 401 ||
            (error.status === 403 &&
              ENDING_CODES.includes(refusalCode(error.detail))));
        // Without an answer, only somebody who acted meanwhile stays.
        if (!ended && (refused || !timeLeft())) {
          ended = true;
          if (!refused || !ENDING_CODES.includes(refusalCode(error.detail)))
            signIn.go(signIn.href());
        }
      } finally {
        window.clearTimeout(limit);
      }
      evaluate(); // before the next question may start, so there is at most one a second
      asking = false;
    };
    /** Somebody has a hint that the session is gone or another: ask, at most once a second. */
    const check = () => {
      const now = Date.now();
      if (ended || asking || now - askedAt < 1000) return;
      if (now >= signIn.signingOutUntil) void ask();
    };
    // another person may have signed in while this tab was at the back
    const shown = () => {
      if (document.visibilityState === "visible") check();
    };
    signIn.check = check;
    document.addEventListener("visibilitychange", shown);
    window.addEventListener("focus", shown);
    const ping = () => {
      window.clearTimeout(timer);
      timer = undefined;
      lastPing = Date.now();
      void data.write(ACTIVITY, "POST").catch(() => {});
    };
    const person = () => {
      if (open) return; // the dialog's own buttons answer
      if (!timeLeft()) return evaluate(); // too late to count, as after the computer slept
      const now = Date.now();
      clock.touch(now);
      if (now - lastShared >= 1000) {
        lastShared = now;
        channel.post(now);
      }
      if (timer !== undefined) return;
      const wait = lastPing + clock.pingMs - now;
      if (wait <= 0) ping();
      else timer = window.setTimeout(ping, wait);
    };
    stay.current = () => {
      const now = Date.now();
      clock.touch(now);
      channel.post(now);
      ping();
      evaluate();
    };
    for (const name of PERSON_EVENTS)
      window.addEventListener(name, person, { capture: true, passive: true });
    const tick = window.setInterval(evaluate, 1000);
    evaluate();
    return () => {
      ended = true;
      signIn.check = () => {};
      document.removeEventListener("visibilitychange", shown);
      window.removeEventListener("focus", shown);
      for (const name of PERSON_EVENTS)
        window.removeEventListener(name, person, { capture: true });
      window.clearInterval(tick);
      window.clearTimeout(timer);
      channel.close();
    };
  }, [firstClock, data, startData]);

  useBackLayer(() => {}, left !== null); // Back never dismisses the warning
  if (left === null) return null;
  return (
    <ModalOverlay
      isOpen
      isDismissable={false}
      data-window
      className={styles.overlay}
      onOpenChange={(open) => {
        if (!open) stay.current(); // Escape keeps the person signed in
      }}
    >
      <Modal className={styles.modal}>
        <Dialog aria-describedby="session-warning">
          <div className={styles.dialogHeader}>
            <Heading slot="title" className={styles.dialogTitle}>
              Signing out soon
            </Heading>
          </div>
          <div className={styles.dialogBody}>
            <p id="session-warning">
              You&apos;ll be signed out in {countdown(left)} because of
              inactivity.
              {hasUnsaved() && " Unsaved changes will be lost."}
            </p>
          </div>
          <div className={styles.dialogFooter}>
            <Button kind="primary" autoFocus onPress={() => stay.current()}>
              Stay signed in
            </Button>
            <Button
              onPress={() => {
                signIn.ended = true; // this window has said what is lost: no second question
                signOut();
              }}
            >
              Sign out
            </Button>
          </div>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
