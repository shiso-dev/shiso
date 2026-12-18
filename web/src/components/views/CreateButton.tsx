import { Suspense, useState } from "react";
import { createPortal } from "react-dom";
import { useNavigate } from "@tanstack/react-router";
import type { ModelConfig, ViewMetadata } from "../../lib/view-types";
import { useRecordFrameHost } from "../PageFrame";
import { creators } from "./creators";
import styles from "./Views.module.css";

export { canCreate } from "../../lib/can-create";
import { canCreate } from "../../lib/can-create";

/** Opens the model's guided dialog when it has one, else the plain create form. */
export function CreateButton({
  config,
  metadata,
  label,
  primary = false,
}: {
  config: ModelConfig;
  metadata: ViewMetadata;
  label: string;
  primary?: boolean;
}) {
  const navigate = useNavigate();
  const [adding, setAdding] = useState(false);
  const Creator = creators.get(config.model);
  return (
    <>
      <button
        className={styles.button}
        data-kind={primary ? "primary" : undefined}
        onClick={() =>
          Creator
            ? setAdding(true)
            : void navigate({ to: `${config.route}/new` })
        }
      >
        {label}
      </button>
      {adding && Creator && (
        <Suspense fallback={<p role="status">Loading form…</p>}>
          <Creator
            config={config}
            metadata={metadata}
            close={() => setAdding(false)}
          />
        </Suspense>
      )}
    </>
  );
}

/** A record page's secondary New, drawn on the control panel's first row when creating is allowed. */
export function RecordNew({
  config,
  metadata,
}: {
  config: ModelConfig;
  metadata: ViewMetadata;
}) {
  const host = useRecordFrameHost("create");
  if (!host || !canCreate(metadata)) return null;
  return createPortal(
    <CreateButton config={config} metadata={metadata} label="New" />,
    host,
  );
}
