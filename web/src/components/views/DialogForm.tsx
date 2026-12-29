import { useRef } from "react";
import { useRecordForm } from "../../lib/use-record-form";
import type {
  ModelConfig,
  RecordData,
  ViewMetadata,
} from "../../lib/view-types";
import { DialogBody, DialogFooter } from "./DialogFrame";
import { FieldInput, InputLabel, FieldGroup, FieldRow } from "./FieldInput";
import { ErrorSummary, useFocusProblems } from "./FormErrors";
import styles from "./Views.module.css";

/** The create form of a guided flow that keeps its dialog (Add server). It draws its fields
 * with the record form's renderer and layout (decision 0122). */
export default function DialogForm({
  config,
  metadata,
  saved,
  cancel,
  closeGuard,
}: {
  config: ModelConfig;
  metadata: ViewMetadata;
  saved: (record: RecordData) => void;
  cancel: () => void;
  closeGuard: { current: () => boolean };
}) {
  const form = useRecordForm({ config, metadata });
  const root = useRef<HTMLFormElement>(null);
  useFocusProblems(root, form, true);
  closeGuard.current = () =>
    !form.busy.current &&
    (!form.latest.current.dirty ||
      window.confirm("Discard your unsaved changes?"));
  async function submit() {
    if (form.busy.current) return; // the first submit is on its way
    const result = await form.save();
    if (result) saved(result);
  }
  if (!form.allowed)
    return (
      <>
        <DialogBody>
          <p role="alert" className={styles.notice}>
            {metadata.create.reason ?? "This form is not available."}
          </p>
        </DialogBody>
        <DialogFooter>
          <button className={styles.button} onClick={cancel}>
            Cancel
          </button>
        </DialogFooter>
      </>
    );
  return (
    <form
      ref={root}
      noValidate
      aria-busy={form.pending}
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
    >
      <DialogBody>
        <ErrorSummary form={form} />
        <FieldGroup>
          {form.nodes.map((node) => (
            <FieldRow
              key={node.field}
              label={<InputLabel node={node} form={form} />}
              field={false}
            >
              <FieldInput node={node} form={form} />
            </FieldRow>
          ))}
        </FieldGroup>
      </DialogBody>
      <DialogFooter>
        <button
          type="submit"
          className={styles.button}
          data-kind="primary"
          aria-disabled={form.pending}
        >
          {form.pending ? "Creating…" : "Create"}
        </button>
        <button
          type="button"
          className={styles.button}
          aria-disabled={form.pending}
          onClick={() => {
            if (!form.pending) cancel();
          }}
        >
          Cancel
        </button>
      </DialogFooter>
    </form>
  );
}
