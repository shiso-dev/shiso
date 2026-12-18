import { shortcutKeys, type ShortcutId } from "../../lib/shortcuts";
import styles from "../views/Views.module.css";

/** Key caps for a registered shortcut, read from the registry (never typed by hand). */
export function Kbd({ id }: { id: ShortcutId }) {
  return (
    <span className={styles.kbds}>
      {shortcutKeys(id).map((part) => (
        <kbd key={part} className={styles.kbd}>
          {part}
        </kbd>
      ))}
    </span>
  );
}
