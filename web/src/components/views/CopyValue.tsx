import { notify } from "../Toasts";
import { Button } from "../ui/Button";
import { fields, text, type FieldProps } from "./Fields";
import styles from "./Views.module.css";

/** A value a person takes somewhere else, such as a public key, with a button that copies it. */
export function CopyValue({ value, node }: FieldProps) {
  async function copy() {
    try {
      await navigator.clipboard.writeText(text(value));
      notify(`${node.label} copied.`);
    } catch {
      notify(
        `Could not copy the ${node.label.toLowerCase()}. Select it and copy.`,
        "error",
      );
    }
  }
  return (
    <span className={styles.actions}>
      <code>{text(value)}</code>
      <Button onPress={() => void copy()}>Copy</Button>
    </span>
  );
}
fields.add("copy_clipboard", CopyValue);
