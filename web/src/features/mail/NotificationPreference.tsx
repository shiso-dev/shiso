import { queryOptions, useQuery } from "@tanstack/react-query";
import { Radio, RadioGroup } from "react-aria-components";
import { readJSON } from "../../api/client";
import type { components } from "../../api/schema";
import { optimistic } from "../../lib/optimistic";
import { useServices } from "../../lib/services";
import { FieldHelp } from "../../components/ui/FieldHelp";
import { HelpTip } from "../../components/ui/Tooltip";
import {
  failedBefore,
  RequestState,
} from "../../components/views/RequestState";
import styles from "../../components/views/Views.module.css";

type Choice = components["schemas"]["NotificationChoice"];

const URL = "/api/v1/mail/preferences";
const HELP = [
  "In SHISO: the bell at the top shows new notifications.",
  "By email: each new one is emailed to you instead. It appears in the bell and the inbox only if it cannot be sent.",
  "You are told about: records you follow, and messages that mention you. Creating a record or writing on it makes you follow it.",
].join("\n");
const NO_SERVER =
  "No outgoing mail server is active. Until there is one, notifications appear in the bell. Ask an administrator to set one up.";

export const query = queryOptions({
  queryKey: ["mail-preferences"],
  queryFn: () => readJSON<Choice>(URL),
  staleTime: 0,
});

/** Preferences, Notifications: how this person is told (Odoo's `notification_type`). */
export default function NotificationPreference() {
  const services = useServices();
  // The loader asked: a failure is shown, not asked for again on arrival (0175).
  const facts = useQuery({ ...query, retryOnMount: false });
  async function choose(notification: Choice["notification"]) {
    const saved = await optimistic<Choice, Choice>(
      services.queryClient,
      query.queryKey,
      {
        apply: (current) => ({ ...current, notification }),
        send: () => services.data.write<Choice>(URL, "PATCH", { notification }),
        settle: (value) => value,
      },
    );
    if (saved) services.notifications.notify("Preferences saved.");
  }
  return (
    <div className={styles.sheet}>
      <section aria-labelledby="notifications">
        <div className={`${styles.helped} ${styles.headingWithHelp}`}>
          <h2 id="notifications">Notifications</h2>
          {/* above its icon: beside it, it would cover the choices it explains */}
          <HelpTip text={HELP} label="Notifications" placement="top" />
        </div>
        {!facts.data ? (
          <RequestState
            error={facts.error}
            asking={failedBefore(facts)}
            retry={() => facts.refetch()}
          />
        ) : (
          <>
            <RadioGroup
              aria-labelledby="notifications"
              value={facts.data.notification}
              onChange={(value) => void choose(value as Choice["notification"])}
              className={styles.choice}
            >
              <Radio value="bell" className={styles.choiceItem}>
                <span className={styles.radio} aria-hidden="true" />
                In SHISO
              </Radio>
              <Radio
                value="email"
                isDisabled={!facts.data.has_email}
                className={styles.choiceItem}
              >
                <span className={styles.radio} aria-hidden="true" />
                By email
              </Radio>
            </RadioGroup>
            {/* one place with its room kept, so that a choice moves nothing */}
            <div className={styles.choiceNote}>
              {facts.data.has_email &&
              facts.data.notification === "email" &&
              !facts.data.can_send ? (
                <FieldHelp tone="issue">{NO_SERVER}</FieldHelp>
              ) : (
                // the address counts only by email; without one, the note says why not
                (facts.data.notification === "email" ||
                  !facts.data.has_email) && (
                  <FieldHelp>{facts.data.note}</FieldHelp>
                )
              )}
            </div>
          </>
        )}
      </section>
    </div>
  );
}
