import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { useServices } from "../../lib/services";
import { RequestState } from "./RequestState";
import styles from "./Views.module.css";

export interface ServerWords {
  result: string;
  lines: string[];
  reason: string;
  message: string;
  outcome: string;
  service: string;
}

/** What the server said to a look or a set-up: root's words, which only who manages servers gets. */
export function useServerWords(operation: string, state: string) {
  const { data } = useServices();
  return useQuery({
    queryKey: ["server-setup-text", operation, state],
    queryFn: () =>
      data.read(
        `/api/v1/server-setup/${operation}/text`,
      ) as Promise<ServerWords>,
  });
}

/** Root's text in its own box: plain, fixed width, no link and nothing to copy, since it comes
 * through the agent. `onRead` says that the lines are on the screen. */
export default function ServerSaid({
  operation,
  server,
  onRead,
}: {
  operation: string;
  server: string;
  onRead?: () => void;
}) {
  const words = useServerWords(operation, "");
  const lines = words.data?.lines;
  const shown = Boolean(lines?.length);
  useEffect(() => {
    if (shown) onRead?.();
  }, [shown, onRead]);
  if (!words.data)
    return (
      <RequestState error={words.error} retry={() => void words.refetch()} />
    );
  if (!shown) return <p role="alert">{words.data.message}</p>;
  return (
    <figure className={styles.said}>
      <figcaption>
        Said by the server {server} about {words.data.service}
      </figcaption>
      <pre dir="ltr" tabIndex={0}>
        {lines!.join("\n")}
      </pre>
      <p>
        The whole of it, with the lines to type, is on the server:{" "}
        <code>sudo shiso-agent job last</code>. Never paste anything else from
        this page into a server.
      </p>
    </figure>
  );
}
