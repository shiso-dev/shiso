import { createPortal } from "react-dom";
import type { ModelConfig, ViewMetadata } from "../../lib/view-types";
import { useIsFolded, useRecordFrameHost } from "../PageFrame";
import { canCreate, CreateButton } from "./CreateButton";
import { ListActions } from "./ListActions";
import styles from "./Views.module.css";

/** The list's buttons, name and gear, in that order: folded into the page frame's title row when
 * the trail is only the page itself, else a row of its own. */
export function ListHeader({
  config,
  metadata,
  label,
  params,
}: {
  config: ModelConfig;
  metadata: ViewMetadata;
  label: string;
  params: URLSearchParams;
}) {
  const folded = useIsFolded();
  const actionsHost = useRecordFrameHost("actions");
  const buttonsHost = useRecordFrameHost("buttons");
  const gear = <ListActions model={config.model} params={params} />;
  const create = canCreate(metadata) && (
    <CreateButton primary config={config} metadata={metadata} />
  );
  // who may add: a line of its own, so it wraps and the bar keeps its name and gear
  const note = !create && metadata.create.quiet && (
    <p className={styles.muted}>{metadata.create.reason}</p>
  );
  return folded ? (
    <>
      {actionsHost && createPortal(gear, actionsHost)}
      {buttonsHost && create && createPortal(create, buttonsHost)}
      {note}
    </>
  ) : (
    <>
      <div className={styles.titleRow}>
        {create}
        <h1 className={styles.title}>{label}</h1>
        {gear}
      </div>
      {note}
    </>
  );
}
