import { useEffect, type RefObject } from "react";
import { inField } from "../../lib/shortcuts";
import type { RecordForm } from "../../lib/use-record-form";
import { inputId } from "./FieldInput";
import styles from "./Views.module.css";

/** The form's fields and where the page shows them. The first is the title field (Name). */
function fieldsOf(form: HTMLElement) {
  // a record's top line stays over what is under it; a dialog has none
  const line =
    (form.closest("main") &&
      document.querySelector("[data-page-frame]")?.getBoundingClientRect()
        .bottom) ||
    0;
  const all = [
    ...form.querySelectorAll<HTMLElement>("input:not([type=checkbox]), select"),
  ];
  const box = all[0]?.getBoundingClientRect();
  return {
    all,
    line,
    // also partly under the line: what is typed next is still the name
    firstSeen: Boolean(
      box && box.bottom > line && box.top < window.innerHeight,
    ),
  };
}

/** Edit stays where the person is: the title field if it is in sight, else the first field in
 * view, else the title field all the same. Never the form, unless it has no field. */
function focusInView(form: HTMLElement | null) {
  if (!form) return;
  const { all, line, firstSeen } = fieldsOf(form);
  const inView = all.find((element) => {
    const box = element.getBoundingClientRect();
    return box.top >= line && box.bottom <= window.innerHeight;
  });
  const field = firstSeen ? all[0] : (inView ?? all[0]);
  if (!field) form.tabIndex = -1;
  (field ?? form).focus({ preventScroll: true });
}

/** After a refused save, focus the first invalid field, else the message list. `focusFirst` also
 * focuses the first field when the form opens; "unless typing" leaves a person who writes elsewhere
 * by then alone: a form whose code came late must not take the rest of a note. */
export function useFocusProblems(
  root: RefObject<HTMLElement | null>,
  form: RecordForm,
  focusFirst: boolean | "unless typing" = false,
) {
  useEffect(() => {
    const before = document.activeElement;
    const invalid = root.current?.querySelector<HTMLElement>(
      '[aria-invalid="true"]',
    );
    if (invalid) invalid.focus();
    else if (form.errors.alert.length)
      root.current?.querySelector<HTMLElement>('[role="alert"]')?.focus();
    else if (
      focusFirst === true ||
      (focusFirst && !inField(document.activeElement))
    ) {
      const give = () => {
        const now = document.activeElement;
        // the person has gone on by then: only the opener and what is around the form give way
        if (
          now?.contains(root.current) ||
          (now === before && !root.current?.contains(now))
        )
          focusInView(root.current);
      };
      // Edit: at once when the title field is in sight, so the next key is in it. Else after
      // `lib/redraw` has put the page back where it was.
      if (
        focusFirst === "unless typing" &&
        root.current &&
        fieldsOf(root.current).firstSeen
      )
        give();
      else requestAnimationFrame(give);
    }
    // Only a new set of messages (or the first draw) moves focus.
  }, [form.errors, root, focusFirst]);
}

/** The messages of a refused save, each linking to its field. */
export function ErrorSummary({ form }: { form: RecordForm }) {
  const { errors } = form;
  if (!errors.alert.length && !Object.keys(errors.fields).length) return null;
  return (
    <div
      role="alert"
      tabIndex={-1}
      className={`${styles.notice} ${styles.errorSummary}`}
    >
      <p>Could not save your changes. Review these messages.</p>
      <ul>
        {errors.alert.map((message, index) => (
          <li key={index}>{message}</li>
        ))}
        {Object.entries(errors.fields).map(([name, messages]) => {
          const node = form.nodes.find((item) => item.field === name);
          const target = node ? inputId(form, node) : name;
          return (
            <li key={name}>
              <a
                href={`#${target}`}
                onClick={(event) => {
                  event.preventDefault();
                  document.getElementById(target)?.focus();
                }}
              >
                {node?.label}: {messages.join(" ")}
              </a>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
