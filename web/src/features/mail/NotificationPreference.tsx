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
  "By email: each new one is emailed to you and the bell does not count it.",
  "No email address: you stay with In SHISO.",
].join("\n");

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
          <HelpTip text={HELP} label="Notifications" />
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
            {!facts.data.has_email ? (
              <FieldHelp>
                Your account has no email address, so SHISO cannot email you.
              </FieldHelp>
            ) : (
              facts.data.notification === "email" &&
              !facts.data.can_send && (
                <FieldHelp tone="issue">
                  No email can be sent yet: no outgoing mail server is active.
                </FieldHelp>
              )
            )}
          </>
        )}
      </section>
    </div>
  );
}
