import { kept } from "../../lib/error-routing";

/** The parts a form draws that load on demand: it waits for them, so it comes in one step. */
export const loadPicker = kept(() => import("./ReferencePicker"));
export const loadLines = kept(() => import("./LineTable"));

/** The form's own code is asked for with the record page: once in, Edit draws the form before
 * the next key press. */
export const loadRecordForm = kept(() =>
  Promise.all([import("./RecordForm"), loadPicker(), loadLines()]).then(
    ([module]) => ({ default: module.RecordFormHost }),
  ),
);
