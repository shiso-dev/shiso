/** The shapes and rules of the guided adoption dialog (decision 0127). */
import type { Look } from "./view-types";

export interface Related {
  id: number;
  name: string;
  kind: string;
  kind_label: string;
  note: string;
}
export interface Affected {
  id: number;
  name: string;
  kind_label: string;
  host_name: string | null;
  isolation: string;
  isolation_label: string | null;
  isolation_look: Look | null;
  members: { id: number; name: string; project: number }[];
}
export interface Plan {
  environment: {
    id: number;
    name: string;
    project: number;
    project_name: string;
    stage: string;
    created: boolean;
  } | null;
  affected: Affected[];
  needs_separation: boolean;
  blocked: string | null;
  adopted: number[];
}
export interface ProjectChoice {
  mode: "existing" | "new";
  id: string;
  name: string;
  client: string;
}
export interface EnvironmentChoice {
  mode: "existing" | "new";
  id: string;
  name: string;
  stage: string;
}
export const STAGES = [
  ["production", "Production"],
  ["staging", "Staging"],
  ["development", "Development"],
] as const;

/** The step (0-based) each field of an error response belongs to. */
const FIELD_STEPS: Record<string, number> = {
  resources: 0,
  project: 1,
  project_name: 1,
  client: 1,
  environment: 2,
  environment_name: 2,
  stage: 2,
  acknowledge: 3,
};
export const FIELD_NAMES = new Set(Object.keys(FIELD_STEPS));
export function stepOf(fields: Record<string, string[]>, last: number) {
  const steps = Object.keys(fields).map((name) => FIELD_STEPS[name]);
  return steps.length ? Math.min(...steps, last) : null;
}

/** The `environment` of the preview and adopt requests: an id, or what to create. */
export function environmentSpec(
  project: ProjectChoice,
  environment: EnvironmentChoice,
  fallbackName = "",
) {
  if (project.mode === "existing" && environment.mode === "existing")
    return Number(environment.id);
  return {
    project:
      project.mode === "existing"
        ? Number(project.id)
        : {
            name: project.name.trim(),
            ...(project.client ? { client: Number(project.client) } : {}),
          },
    stage: environment.stage,
    ...(environment.name.trim() || fallbackName
      ? { name: environment.name.trim() || fallbackName }
      : {}),
  };
}

/** What the person must still fill in before leaving the project or environment step. */
export function missing(
  step: number,
  project: ProjectChoice,
  environment: EnvironmentChoice,
): Record<string, string[]> {
  if (step === 1 && project.mode === "existing" && !project.id)
    return { project: ["Choose a project."] };
  if (step === 1 && project.mode === "new" && !project.name.trim())
    return { project_name: ["Name the new project."] };
  if (step === 2 && environment.mode === "existing" && !environment.id)
    return { environment: ["Choose an environment."] };
  if (step === 2 && environment.mode === "new" && !environment.stage)
    return { stage: ["Choose a stage."] };
  return {};
}
