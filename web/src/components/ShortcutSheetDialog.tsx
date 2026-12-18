import { SHORTCUTS, useActiveShortcuts, type Scope } from "../lib/shortcuts";
import { Kbd } from "./ui/Kbd";
import { DialogBody, DialogHeader, DialogShell } from "./views/DialogFrame";
import styles from "./views/Views.module.css";

const SCOPE_LABELS: Record<Scope, string> = {
  global: "Anywhere",
  record: "On a record",
  list: "On a list",
  dialog: "In a dialog",
};

/** The `?` sheet: the shortcuts that work on this page, grouped by where they apply. */
export default function ShortcutSheetDialog({ close }: { close: () => void }) {
  const active = useActiveShortcuts();
  const scopes = (Object.keys(SCOPE_LABELS) as Scope[])
    .map((scope) => ({
      scope,
      ids: active.filter((id) => SHORTCUTS[id].scope === scope),
    }))
    .filter((group) => group.ids.length);
  return (
    <DialogShell close={close}>
      <DialogHeader title="Keyboard shortcuts" close={close} />
      <DialogBody>
        {scopes.map(({ scope, ids }) => (
          <section key={scope}>
            <h3>{SCOPE_LABELS[scope]}</h3>
            <ul className={styles.shortcutList}>
              {ids.map((id) => (
                <li key={id}>
                  <span>{SHORTCUTS[id].label}</span>
                  <Kbd id={id} />
                </li>
              ))}
            </ul>
          </section>
        ))}
      </DialogBody>
    </DialogShell>
  );
}
