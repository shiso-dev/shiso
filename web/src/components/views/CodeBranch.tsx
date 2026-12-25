import { lazy, Suspense, useState } from "react";
import { writeJSON } from "../../api/client";
import { modelRoute, recordPath } from "../../api/model-path";
import { actionWords } from "../../lib/action-words";
import { useOpenCreate } from "../../lib/use-open-create";
import { useServices } from "../../lib/services";
import { notify } from "../Toasts";
import { Button } from "../ui/Button";
import { fields, object, Status, text, type FieldProps } from "./Fields";
import { RecordLink } from "./RecordLink";
import styles from "./Views.module.css";
import { later } from "../../lib/error-routing";

const ChooseBranchDialog = lazy(later(() => import("./ChooseBranchDialog")));
const ConfirmDialog = lazy(later(() => import("./ConfirmDialog")));
const GONE = "Deleted at the Git host";

/** The branch an environment follows, with the buttons that choose another one or none, or what to
 * do before there is one to choose. Its own widget because the choice is a record beside the
 * environment: whoever manages the source may change it without being allowed to edit the
 * environment. */
function CodeBranch({ value, record }: FieldProps) {
  const { queryClient, startData } = useServices();
  const openCreate = useOpenCreate();
  const [asked, setAsked] = useState<"choose" | "remove" | null>(null);
  const chosen = object(value);
  const id = chosen.id as number | null;
  const name = text(chosen.name);
  const may = chosen.can_choose === true;
  const words = actionWords("remove", "Remove branch", name);
  if (chosen.repository == null)
    return (
      <span className={styles.actions}>
        <span className={styles.muted}>No main repository yet.</span>
        <Button
          onPress={() =>
            openCreate(
              { route: "/repositories", parameters: { project: "$project" } },
              record,
            )
          }
        >
          Add repository
        </Button>
      </span>
    );
  if (id == null && may && chosen.has_branches !== true)
    return (
      <span className={styles.muted}>
        No branches yet:{" "}
        <RecordLink
          to={`/repositories/${text(chosen.repository)}`}
          label="fetch the repository"
        />{" "}
        first.
      </span>
    );
  return (
    <span className={styles.actions}>
      {name ? (
        <span>{name}</span>
      ) : (
        <span className={styles.muted}>No branch chosen yet</span>
      )}
      {chosen.gone === true && (
        <Status
          value={GONE}
          look={{ label: GONE, tone: "warning", icon: "warning" }}
        />
      )}
      {may && <Button onPress={() => setAsked("choose")}>Choose branch</Button>}
      {may && id != null && (
        <Button onPress={() => setAsked("remove")}>Remove branch</Button>
      )}
      <Suspense fallback={null}>
        {asked === "choose" && (
          <ChooseBranchDialog
            environment={record}
            chosen={{
              id,
              branch: chosen.branch as number | null,
              name,
              repository: text(chosen.repository),
            }}
            close={() => setAsked(null)}
          />
        )}
        {asked === "remove" && (
          <ConfirmDialog
            words={words}
            label="Remove branch"
            sentence="Without a branch this environment follows no code."
            destructive
            confirm={async () => {
              await writeJSON(
                recordPath(modelRoute("source.environmentbranch"), id!),
                "DELETE",
                startData.csrf_token,
              );
              await queryClient.invalidateQueries({
                predicate: (query) => query.queryKey[0] !== "views",
              });
              notify(words.toast);
            }}
            close={() => setAsked(null)}
          />
        )}
      </Suspense>
    </span>
  );
}
fields.add("code_branch", CodeBranch);
