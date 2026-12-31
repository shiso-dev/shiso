import { useRef } from "react";
import { copyText } from "../../lib/copy";
import { notify } from "../Toasts";
import { Button } from "../ui/Button";
import { fields, text, type FieldProps } from "./Fields";
import styles from "./Views.module.css";

/** A value that stands on the screen, and the button's press that copies it. */
function useCopy(value: string, what: string) {
  const shown = useRef<HTMLElement>(null);
  async function copy() {
    if (await copyText(value, shown.current, what.toLowerCase()))
      notify(`${what} copied.`);
  }
  return { shown, copy };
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
  const { shown, copy } = useCopy(value, what);
  return (
    <div className={styles.command}>
      <code ref={shown} {...marks}>
        {value}
      </code>
      <Button onPress={() => void copy()}>Copy {what.toLowerCase()}</Button>
    </div>
  );
}

/** A value a person takes somewhere else, such as a public key, with a button that copies it. */
export function CopyValue({ value, node }: FieldProps) {
  const { shown, copy } = useCopy(text(value), node.label);
  return (
    <span className={styles.actions}>
      <code ref={shown}>{text(value)}</code>
      <Button onPress={() => void copy()}>Copy</Button>
    </span>
  );
}
fields.add("copy_clipboard", CopyValue);
