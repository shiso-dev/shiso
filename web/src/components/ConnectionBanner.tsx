import { useEffect, useState } from "react";
import { useServices } from "../lib/services";
import {
  lastGoodTime,
  OFFLINE_MESSAGE,
  probe,
  useOffline,
} from "../api/connection";
import { Button } from "./ui/Button";
import { Icon } from "./views/Icon";
import styles from "./Shell.module.css";

/** How long to wait before the first automatic retry, doubled each time up to the cap. */
const RETRY_FIRST_MS = 2000;
const RETRY_CAP_MS = 30_000;

/** The one banner for "the server cannot be reached" (decision 0130). While it shows, blocks
 * keep their last data and say nothing of their own, a form keeps its changes and saves them
 * when the connection is back, and the app retries by itself (a growing pause between tries,
 * and at once when the device comes back online). */
export function ConnectionBanner() {
  const { queryClient } = useServices();
  const offline = useOffline();
  const [retrying, setRetrying] = useState(false);
  async function retry() {
    if (await probe()) await queryClient.refetchQueries({ type: "active" });
  }
  useEffect(() => {
    if (!offline) return;
    let pause = RETRY_FIRST_MS;
    let timer = 0;
    const again = async () => {
      if (await probe()) {
        void queryClient.refetchQueries({ type: "active" });
        return;
      }
      pause = Math.min(pause * 2, RETRY_CAP_MS);
      timer = window.setTimeout(again, pause);
    };
    timer = window.setTimeout(again, pause);
    const online = () => {
      window.clearTimeout(timer);
      void again();
    };
    window.addEventListener("online", online);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("online", online);
    };
  }, [offline, queryClient]);
  if (!offline) return null;
  const time = lastGoodTime().toLocaleTimeString("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
  });
  return (
    <div role="alert" className={styles.connection}>
      <Icon name="triangle-alert" />
      <p>
        {OFFLINE_MESSAGE} The data shown is from {time}. Your changes are kept
        and will be saved when the connection is back.
      </p>
      <Button
        icon="refresh-cw"
        loading={retrying}
        onPress={() => {
          setRetrying(true);
          void retry().finally(() => setRetrying(false));
        }}
      >
        Retry now
      </Button>
    </div>
  );
}
