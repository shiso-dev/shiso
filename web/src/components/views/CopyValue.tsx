import { notify } from "../Toasts";
import { Button } from "../ui/Button";
import { fields, text, type FieldProps } from "./Fields";
import styles from "./Views.module.css";

async function copy(value: string, what: string) {
  try {
    await navigator.clipboard.writeText(value);
    notify(`${what} copied.`);
  } catch {
    notify(
      `Could not copy the ${what.toLowerCase()}. Select it and copy.`,
      "error",
    );
  }
}

/** A line or a token that is typed on a server, in its own box with the button that copies it. */
export function CommandBox({
  value,
  what,
  ...marks
}: {
  value: string;
  what: string;
  [mark: `data-${string}`]: boolean;
}) {
  return (
    <div className={styles.command}>
      <code {...marks}>{value}</code>
      <Button onPress={() => void copy(value, what)}>
        Copy {what.toLowerCase()}
      </Button>
    </div>
  );
}

/** A value a person takes somewhere else, such as a public key, with a button that copies it. */
export function CopyValue({ value, node }: FieldProps) {
  return (
    <span className={styles.actions}>
      <code>{text(value)}</code>
      <Button onPress={() => void copy(text(value), node.label)}>Copy</Button>
    </span>
  );
}
fields.add("copy_clipboard", CopyValue);
