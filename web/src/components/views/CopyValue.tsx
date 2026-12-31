import { useRef } from "react";
import { copyText } from "../../lib/copy";
import { notify } from "../Toasts";
import { Button } from "../ui/Button";
import { fields, text, type FieldProps } from "./Fields";
import styles from "./Views.module.css";

/** A value a person takes somewhere else, such as a public key, with a button that copies it. */
function CopyValue({ value, node }: FieldProps) {
  const shown = useRef<HTMLElement>(null);
  async function copy() {
    const what = node.label.toLowerCase();
    if (await copyText(text(value), shown.current, what))
      notify(`${node.label} copied.`);
  }
  return (
    <span className={styles.actions}>
      <code ref={shown}>{text(value)}</code>
      <Button onPress={() => void copy()}>Copy</Button>
    </span>
  );
}
fields.add("copy_clipboard", CopyValue);
