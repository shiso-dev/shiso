import { useEffect, type RefObject } from "react";
import { inField } from "../../lib/shortcuts";
import type { RecordForm } from "../../lib/use-record-form";
import { inputId } from "./FieldInput";
import styles from "./Views.module.css";

/** The record's own fields, never a control of a list or a tab; the first is the title field. "Seen" is in sight as a whole, with the word
 * that stands over it: what is half under a record's top line counts as out of sight. */
function fieldsOf(form: HTMLElement) {
  // the top line stays over what is under it; a dialog has none
  const line =
    (form.closest("main") &&
      document.querySelector("[data-page-frame]")?.getBoundingClientRect()
        .bottom) ||
    0;
  const all = [
    ...form.querySelectorAll<HTMLElement>(
      "[data-field] :is(input:not([type=checkbox]), textarea)",
    ),
  ];
  const wordOf = (element: HTMLElement) =>
    element.closest("[data-title-stack]") ??
    (element as HTMLInputElement | HTMLTextAreaElement).labels?.[0] ??
    element;
  const seen = (element: HTMLElement) => {
    const word = wordOf(element);
    const box = element.getBoundingClientRect();
    return (
      Math.min(box.top, word.getBoundingClientRect().top) >= line &&
      box.bottom <= window.innerHeight
    );
  };
  return { all, seen, wordOf };
}

/** Edit stays where the person is: the first field in sight (the title field comes first). With
 * none in sight it is the title field, and the page goes there at the first letter, not before.
 * Never the form, unless it has no field. */
function focusInView(form: HTMLElement | null) {
  if (!form) return;
  const { all, seen, wordOf } = fieldsOf(form);
  const field = all.find(seen) ?? all[0];
  if (!field) form.tabIndex = -1;
  (field ?? form).focus({ preventScroll: true });
  // the browser would bring the field without the word over it
  field?.addEventListener(
    "beforeinput",
    () => {
      if (!seen(field)) wordOf(field).scrollIntoView?.({ block: "center" });
    },
    { once: true },
  );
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
    const refused = Object.keys(form.errors.fields)[0];
    if (invalid) invalid.focus();
    else if (refused && form.reveal?.current?.(refused)) return;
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
      const fields = root.current && fieldsOf(root.current);
      const title = fields?.all[0];
      if (focusFirst === "unless typing" && title && fields.seen(title)) give();
      else requestAnimationFrame(give);
    }
    // Only a new set of messages (or the first draw) moves focus: `alert` is new with each save,
    // and stays when a changed field loses its own error.
  }, [form.errors.alert, root, focusFirst]); // eslint-disable-line react-hooks/exhaustive-deps
}

/** The messages of a refused save, each linking to its field. */
export function ErrorSummary({
  form,
  alertOnly = false,
}: {
  form: RecordForm;
  /** Leaves out what stands at a field: a page that says each message there, and only there. */
  alertOnly?: boolean;
}) {
  const { errors } = form;
  const named = alertOnly ? [] : Object.entries(errors.fields);
  if (!errors.alert.length && !named.length) return null;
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
        {named.map(([name, messages]) => {
          const node = form.nodes.find((item) => item.field === name);
          const target = node ? inputId(form, node) : name;
          return (
            <li key={name}>
              <a
                href={`#${target}`}
                onClick={(event) => {
                  event.preventDefault();
                  const box = document.getElementById(target);
                  if (box) box.focus();
                  else form.reveal?.current?.(name);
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
