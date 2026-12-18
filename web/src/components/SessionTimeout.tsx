import { useEffect, useRef, useState } from "react";
import { Dialog, Heading, Modal, ModalOverlay } from "react-aria-components";
import { signIn } from "../api/client";
import { useServices } from "../lib/services";
import { countdown, SessionClock, shareActivity } from "../lib/session-timeout";
import { hasUnsaved } from "../lib/unsaved";
import { announce, notify } from "./Toasts";
import { Button } from "./ui/Button";
import { useBackLayer } from "./ui/Popover";
import styles from "./views/Views.module.css";

const PERSON_EVENTS = ["keydown", "pointerdown", "wheel", "scroll"] as const;

/** Warns two minutes before the idle sign-out and reports that the person is typing, clicking or
 * scrolling (decision 0123). The server decides; at expiry this goes to sign-in and saves nothing. */
export function SessionTimeout({ signOut }: { signOut: () => void }) {
  const { startData, data } = useServices();
  const [clock] = useState(() => new SessionClock(startData.session));
  const [left, setLeft] = useState<number | null>(null);
  const stay = useRef<() => void>(() => {});

  useEffect(() => {
    let lastPing = Date.now();
    let lastShared = 0;
    let timer: number | undefined;
    let open = false;
    let notified = false;
    let ended = false;
    const channel = shareActivity((at) => {
      clock.touch(at);
      evaluate();
    });
    const evaluate = () => {
      const now = Date.now();
      if (ended) return;
      if (clock.idleLeft(now) <= 0 || clock.maxLeft(now) <= 0) {
        ended = true;
        signIn.go(signIn.href());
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
    const ping = () => {
      window.clearTimeout(timer);
      timer = undefined;
      lastPing = Date.now();
      void data.write("/api/v1/session/activity", "POST").catch(() => {});
    };
    const person = () => {
      if (open) return; // the dialog's own buttons answer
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
      for (const name of PERSON_EVENTS)
        window.removeEventListener(name, person, { capture: true });
      window.clearInterval(tick);
      window.clearTimeout(timer);
      channel.close();
    };
  }, [clock, data]);

  useBackLayer(() => {}, left !== null); // Back never dismisses the warning
  if (left === null) return null;
  return (
    <ModalOverlay
      isOpen
      isDismissable={false}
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
            <Button onPress={signOut}>Sign out</Button>
          </div>
        </Dialog>
      </Modal>
    </ModalOverlay>
  );
}
