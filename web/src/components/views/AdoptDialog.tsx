import { allChosen } from "../../lib/choosing";
import { reportError } from "../../lib/error-routing";
import { useEffect, useEffectEvent, useId, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { WriteError } from "../../api/client";
import {
  FIELD_NAMES,
  environmentSpec,
  missing,
  stepOf,
  type EnvironmentChoice,
  type Plan,
  type ProjectChoice,
  type Related,
} from "../../lib/adoption";
import { formErrors } from "../../lib/form-errors";
import { STALE_SLOW_MS } from "../../lib/limits";
import { useServices } from "../../lib/services";
import { holdUnsaved } from "../../lib/unsaved";
import { loadViews } from "../../lib/view-data";
import type { RecordData } from "../../lib/view-types";
import { notify } from "../Toasts";
import {
  DialogBody,
  DialogFooter,
  DialogHeader,
  DialogShell,
} from "./DialogFrame";
import { FoundStep, RelatedItems, SeparationStep } from "./AdoptReview";
import { PickStep } from "./AdoptPick";
import { FieldHelp } from "../ui/FieldHelp";
import { text } from "./Fields";
import { EnvironmentStep, ProjectStep } from "./AdoptSteps";
import { ProgressTracker } from "./ProgressTracker";
import styles from "./Views.module.css";
import { listActionPath, modelRoute } from "../../api/model-path";

const STEPS = ["Found", "Project", "Environment", "Separation"];
const FIXED_STEPS = ["Found", "Environment", "Separation"];
type Errors = Record<string, string[]>;

/** The guided adoption of found items (decision 0127): what was found, the project, the
 * environment and stage, then the separation check the server previews before anything is
 * saved. Databases belong to an environment; a selection without one has only the first step.
 * With `project` (decision 0128, "Add existing environment" on a project) the project is fixed,
 * its step is skipped and the first step picks the found databases instead of receiving them. */
export default function AdoptDialog({
  rows: given = [],
  project: fixed,
  close,
  done,
}: {
  rows?: RecordData[];
  project?: { id: number };
  close: () => void;
  done: () => void;
}) {
  const services = useServices();
  const navigate = useNavigate();
  const [step, setStep] = useState(0);
  const reasonId = useId();
  const [picked, setPicked] = useState(new Map<number, RecordData>());
  const rows = fixed ? [...picked.values()] : given;
  const [project, setProject] = useState<ProjectChoice>({
    mode: "existing",
    id: fixed ? String(fixed.id) : "",
    name: "",
    client: "",
  });
  const [environment, setEnvironment] = useState<EnvironmentChoice>({
    mode: "existing",
    id: "",
    name: "",
    stage: "",
  });
  const [acknowledged, setAcknowledged] = useState(false);
  const [errors, setErrors] = useState<Errors>({});
  const [alerts, setAlerts] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [touched, setTouched] = useState(false);
  const [adopted, setAdopted] = useState(false); // the preview is over once the items are in
  useEffect(() => (touched ? holdUnsaved() : undefined), [touched]);

  const selected = rows.map((row) => Number(row.id));
  const related = useQuery({
    queryKey: ["adoption-related", selected],
    queryFn: () =>
      services.data.read<Related[]>(
        `${listActionPath(modelRoute("discovery.resource"), "adoption-related")}?${new URLSearchParams({ resources: selected.join(",") })}`,
      ),
    enabled: selected.length > 0,
    retry: false,
  });
  const [checked, setChecked] = useState<Set<number> | null>(null);
  const chosen =
    checked ?? new Set((related.data ?? []).map((item) => item.id));
  const ids = [
    ...selected,
    ...(related.data ?? [])
      .map((item) => item.id)
      .filter((id) => chosen.has(id)),
  ];
  const databases = [
    ...rows,
    ...(related.data ?? []).filter((item) => chosen.has(item.id)),
  ].filter((item) => item.kind === "database");
  const hasDatabase = Boolean(fixed) || databases.length > 0;
  const steps = fixed ? FIXED_STEPS : STEPS;
  const last = hasDatabase ? STEPS.length - 1 : 0;
  const stages = hasDatabase ? steps : steps.slice(0, 1);
  // a fixed project has no project step: the tracker counts one fewer after it
  const shown = fixed && step > 1 ? step - 1 : step;
  const hop = (from: number, by: 1 | -1) =>
    fixed && from + by === 1 ? from + 2 * by : from + by;
  const mayCreate = (model: string) => ({
    queryKey: ["views", model],
    queryFn: () => loadViews(model, services.viewCache),
    staleTime: STALE_SLOW_MS,
    retry: false,
  });
  // a new project and a new environment in an existing one are two rights
  const projectViews = useQuery(mayCreate("tenancy.Project"));
  const environmentViews = useQuery(mayCreate("tenancy.Environment"));
  const canCreate = projectViews.data?.create.allowed ?? false;
  const canCreateEnvironment = environmentViews.data?.create.allowed ?? false;
  const body = {
    resources: ids,
    ...(hasDatabase
      ? {
          environment: environmentSpec(
            project,
            environment,
            text(databases[0]?.name),
          ),
        }
      : {}),
  };

  const preview = useQuery({
    queryKey: ["adoption-preview", body],
    queryFn: () =>
      services.data.write<Plan>(
        listActionPath(modelRoute("discovery.resource"), "adoption-preview"),
        "POST",
        body,
      ),
    enabled: step === last && last > 0 && !adopted,
    retry: false,
    gcTime: 0,
    staleTime: 0,
  });

  function problem(failure: unknown) {
    // No answer is the banner's to say; anything else that is not a refusal was reported already.
    if (!(failure instanceof WriteError)) return;
    const { fields, alert } = formErrors(failure.detail, FIELD_NAMES);
    setErrors(fields);
    // a fixed project has no field to show its refusal on
    setAlerts(fixed ? [...alert, ...(fields.project ?? [])] : alert);
    const back = stepOf(fields, last);
    if (back !== null && back !== step) setStep(fixed && back === 1 ? 0 : back);
  }
  const refused = useEffectEvent(problem);
  useEffect(() => {
    if (preview.error) refused(preview.error);
  }, [preview.error]);

  // read after a wait for a record field, which may just have taken one
  const latest = useRef({ project, environment });
  latest.current = { project, environment };

  function change<T>(set: (value: T) => void) {
    return (value: T) => {
      set(value);
      setTouched(true);
      setErrors({});
      setAlerts([]);
    };
  }
  const changeProject = change((next: ProjectChoice) => {
    latest.current.project = next;
    setProject(next);
    if (next.id !== project.id || next.mode !== project.mode)
      setEnvironment({ mode: "existing", id: "", name: "", stage: "" });
  });
  const changeEnvironment = change((next: EnvironmentChoice) => {
    latest.current.environment = next;
    setEnvironment(next);
  });

  const nothingChosen = Boolean(fixed) && step === 0 && selected.length === 0;

  async function next() {
    if (!(await allChosen("adopt-"))) return;
    const problems = missing(
      step,
      latest.current.project,
      latest.current.environment,
    );
    if (Object.keys(problems).length) {
      setErrors(problems);
      return;
    }
    setErrors({});
    setAlerts([]);
    setAcknowledged(false);
    setStep(hop(step, 1));
  }
  async function adopt() {
    setBusy(true);
    setAlerts([]);
    try {
      const plan = await services.data.write<Plan>(
        listActionPath(modelRoute("discovery.resource"), "adopt-many"),
        "POST",
        { ...body, acknowledge: acknowledged },
      );
      notify(
        `Adopted ${plan.adopted.length} ${plan.adopted.length === 1 ? "item" : "items"}.`,
      );
      setAdopted(true);
      // everything the adoption changed, except the preview that has just been acted on
      void services.queryClient.invalidateQueries({
        predicate: (query) => query.queryKey[0] !== "adoption-preview",
      });
      setTouched(false);
      done();
      if (plan.environment)
        void navigate({
          to: `/projects/${plan.environment.project}`,
          search: () => ({
            view: "workspace",
            child: String(plan.environment!.id),
          }),
          state: { navigationKind: "drill-in", pointer: false },
        });
    } catch (failure) {
      if (reportError(failure, { fields: true }) === "fields") problem(failure);
    } finally {
      setBusy(false);
    }
  }
  const plan = preview.data;
  const blocked = Boolean(
    plan?.blocked || (plan?.needs_separation && !acknowledged) || !plan,
  );
  const lastStep = step === last;
  const leave = () => {
    if (!busy && (!touched || window.confirm("Discard your unsaved changes?")))
      close();
  };
  return (
    <DialogShell close={leave} dismissable={!busy}>
      <DialogHeader
        title={fixed ? "Add existing environment" : "Adopt found items"}
        close={leave}
        disabled={busy}
      />
      <DialogBody>
        {stages.length > 1 && (
          <ProgressTracker value="" stages={stages} step={shown} compact />
        )}
        {alerts.length > 0 && (
          <p role="alert" className={styles.notice}>
            {alerts.join(" ")}
          </p>
        )}
        {step === 0 && fixed && (
          <>
            <PickStep
              picked={picked}
              error={errors.resources}
              toggle={change((row: RecordData) => {
                const next = new Map(picked);
                if (!next.delete(Number(row.id))) next.set(Number(row.id), row);
                setPicked(next);
                setChecked(null);
              })}
            />
            <RelatedItems
              related={related.data ?? []}
              checked={chosen}
              toggle={change((id: number) => {
                const set = new Set(chosen);
                if (!set.delete(id)) set.add(id);
                setChecked(set);
              })}
              failed={related.isError}
            />
            {nothingChosen && (
              <FieldHelp id={reasonId}>
                Choose at least one found database.
              </FieldHelp>
            )}
          </>
        )}
        {step === 0 && !fixed && (
          <FoundStep
            rows={rows}
            related={related.data ?? []}
            checked={chosen}
            toggle={change((id: number) => {
              const set = new Set(chosen);
              if (!set.delete(id)) set.add(id);
              setChecked(set);
            })}
            failed={related.isError}
          />
        )}
        {step === 1 && (
          <ProjectStep
            project={project}
            set={changeProject}
            canCreate={canCreate}
            errors={errors}
          />
        )}
        {step === 2 && (
          <EnvironmentStep
            project={project}
            environment={environment}
            set={changeEnvironment}
            canCreate={canCreateEnvironment}
            errors={errors}
            defaultName={text(databases[0]?.name)}
          />
        )}
        {step === 3 && (
          <SeparationStep
            plan={plan}
            loading={preview.isFetching}
            acknowledged={acknowledged}
            acknowledge={change(setAcknowledged)}
          />
        )}
      </DialogBody>
      <DialogFooter>
        {lastStep ? (
          <button
            type="button"
            className={styles.button}
            data-kind="primary"
            aria-disabled={busy || (last > 0 && blocked)}
            onClick={() => {
              if (!busy && !(last > 0 && blocked)) void adopt();
            }}
          >
            {busy ? "Adopting…" : "Adopt"}
          </button>
        ) : (
          <button
            type="button"
            className={styles.button}
            data-kind="primary"
            disabled={related.isPending && selected.length > 0}
            aria-disabled={nothingChosen || undefined}
            aria-describedby={nothingChosen ? reasonId : undefined}
            onClick={() => {
              if (!nothingChosen) next();
            }}
          >
            Next
          </button>
        )}
        {step > 0 && (
          <button
            type="button"
            className={styles.button}
            disabled={busy}
            onClick={() => {
              setErrors({});
              setAlerts([]);
              setStep(hop(step, -1));
            }}
          >
            Back
          </button>
        )}
        <button
          type="button"
          className={styles.button}
          disabled={busy}
          onClick={leave}
        >
          Cancel
        </button>
      </DialogFooter>
    </DialogShell>
  );
}
