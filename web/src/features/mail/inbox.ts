import { readWithBody } from "../../api/client";
import { listActionPath, modelRoute } from "../../api/model-path";
import { useServices } from "../../lib/services";

export const INBOX = modelRoute("mail.notification");

type Which =
  { ids: number[] } | { up_to: number; model?: string; record_id?: string };

/** Marks notifications as read and draws the bell and the inbox again. `background`: the page does
 * it, not the person. It may be sent twice without harm, so it carries no Idempotency-Key. */
export function useMarkRead() {
  const { queryClient, startData } = useServices();
  return async (which: Which, background = false) => {
    await readWithBody(
      listActionPath(INBOX, "read"),
      startData.csrf_token,
      which,
      background,
    );
    await queryClient.invalidateQueries({ queryKey: ["list", INBOX] });
  };
}
