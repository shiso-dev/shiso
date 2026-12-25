import { lazy, Suspense, useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import { Radio, RadioGroup } from "react-aria-components";
import { readJSON } from "../../api/client";
import { FieldGroup, FieldRow } from "./FieldInput";
import {
  STAGES,
  type EnvironmentChoice,
  type ProjectChoice,
} from "../../lib/adoption";
import type { ListPage } from "../../lib/view-types";
import { text } from "./Fields";
import { FieldHelp } from "../ui/FieldHelp";
import { Select } from "../ui/Select";
import styles from "./Views.module.css";
import { modelRoute } from "../../api/model-path";
import { later } from "../../lib/error-routing";

const ReferencePicker = lazy(later(() => import("./ReferencePicker")));
type Errors = Record<string, string[]>;

function Row({
  name,
  label,
  errors,
  children,
}: {
  name: string;
  label: string;
  errors: Errors;
  children: React.ReactNode;
}) {
  return (
    <FieldRow label={label} htmlFor={`adopt-${name}`}>
      {children}
      {errors[name] && (
        <FieldHelp tone="error" id={`adopt-${name}-error`}>
          {errors[name].join(" ")}
        </FieldHelp>
      )}
    </FieldRow>
  );
}
function Picker({
  name,
  label,
  endpoint,
  value,
  errors,
  onChange,
}: {
  name: string;
  label: string;
  endpoint: string;
  value: string;
  errors: Errors;
  onChange: (value: string) => void;
}) {
  return (
    <Row name={name} label={label} errors={errors}>
      <Suspense fallback={null}>
        <ReferencePicker
          id={`adopt-${name}`}
          label={label}
          endpoint={endpoint}
          value={value || null}
          invalid={Boolean(errors[name])}
          describedBy={errors[name] ? `adopt-${name}-error` : undefined}
          onChange={(next) => onChange(next == null ? "" : String(next))}
        />
      </Suspense>
    </Row>
  );
}
function Choice({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: string;
  options: [string, string][];
  onChange: (value: string) => void;
}) {
  return (
    <RadioGroup
      aria-label={label}
      value={value}
      onChange={onChange}
      className={styles.choice}
    >
      {options.map(([key, name]) => (
        <Radio key={key} value={key} className={styles.choiceItem}>
          <span className={styles.radio} aria-hidden="true" />
          {name}
        </Radio>
      ))}
    </RadioGroup>
  );
}

export function ProjectStep({
  project,
  set,
  canCreate,
  errors,
}: {
  project: ProjectChoice;
  set: (next: ProjectChoice) => void;
  canCreate: boolean;
  errors: Errors;
}) {
  return (
    <>
      {canCreate && (
        <Choice
          label="Project source"
          value={project.mode}
          options={[
            ["existing", "An existing project"],
            ["new", "A new project"],
          ]}
          onChange={(mode) => set({ ...project, mode: mode as "new" })}
        />
      )}
      <FieldGroup>
        {project.mode === "existing" ? (
          <Picker
            name="project"
            label="Project"
            endpoint={modelRoute("tenancy.project")}
            value={project.id}
            errors={errors}
            onChange={(id) => set({ ...project, id })}
          />
        ) : (
          <>
            <Row name="project_name" label="Project name" errors={errors}>
              <input
                id="adopt-project_name"
                value={project.name}
                aria-invalid={errors.project_name ? true : undefined}
                onChange={(event) =>
                  set({ ...project, name: event.target.value })
                }
              />
            </Row>
            <Picker
              name="client"
              label="Client"
              endpoint={modelRoute("tenancy.client")}
              value={project.client}
              errors={errors}
              onChange={(client) => set({ ...project, client })}
            />
          </>
        )}
      </FieldGroup>
    </>
  );
}

export function EnvironmentStep({
  project,
  environment,
  set,
  canCreate,
  errors,
  defaultName,
}: {
  /** What a new environment is called when the person leaves the name empty. */
  defaultName: string;
  project: ProjectChoice;
  environment: EnvironmentChoice;
  set: (next: EnvironmentChoice) => void;
  canCreate: boolean;
  errors: Errors;
}) {
  const existing = project.mode === "existing" && project.id;
  const found = useQuery({
    queryKey: ["adoption-environments", project.id],
    queryFn: () =>
      readJSON<ListPage>(
        `${modelRoute("tenancy.environment")}?${new URLSearchParams({ project: project.id, page_size: "100" })}`,
      ),
    enabled: Boolean(existing),
  });
  const options = found.data?.results ?? [];
  const mode =
    existing && found.isPending
      ? environment.mode
      : options.length && environment.mode === "existing"
        ? "existing"
        : "new";
  // A project without environments (or a new one) can only get a new one.
  useEffect(() => {
    if (mode !== environment.mode) set({ ...environment, mode });
  }, [mode, environment, set]);
  return (
    <>
      {canCreate && options.length > 0 && (
        <Choice
          label="Environment source"
          value={mode}
          options={[
            ["existing", "An existing environment"],
            ["new", "A new environment"],
          ]}
          onChange={(next) =>
            set({ ...environment, mode: next as "new" | "existing" })
          }
        />
      )}
      {found.isError && (
        <p role="alert" className={styles.notice}>
          Could not load the environments of this project.
        </p>
      )}
      <FieldGroup>
        {mode === "existing" ? (
          <Row name="environment" label="Environment" errors={errors}>
            <Select
              id="adopt-environment"
              label="Environment"
              value={environment.id}
              placeholder="Choose an environment"
              disabled={found.isPending}
              busy={found.isPending}
              invalid={Boolean(errors.environment)}
              options={options.map((item) => ({
                value: String(item.id),
                label: `${text(item.name)} (${text(item.kind)})`,
              }))}
              onChange={(id) => set({ ...environment, id })}
            />
          </Row>
        ) : (
          <>
            <Row
              name="environment_name"
              label="Environment name"
              errors={errors}
            >
              <input
                id="adopt-environment_name"
                value={environment.name}
                placeholder={
                  defaultName ? `Defaults to ${defaultName}` : undefined
                }
                aria-invalid={errors.environment_name ? true : undefined}
                onChange={(event) =>
                  set({ ...environment, name: event.target.value })
                }
              />
            </Row>
            <Row name="stage" label="Stage" errors={errors}>
              <Select
                id="adopt-stage"
                label="Stage"
                value={environment.stage}
                placeholder="Choose a stage"
                invalid={Boolean(errors.stage)}
                options={STAGES.map(([value, label]) => ({ value, label }))}
                onChange={(stage) => set({ ...environment, stage })}
              />
            </Row>
          </>
        )}
      </FieldGroup>
    </>
  );
}
