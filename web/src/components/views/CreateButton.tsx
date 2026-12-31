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
  primary = false,
  press,
}: {
  config: ModelConfig;
  metadata: ViewMetadata;
  primary?: boolean;
  /** Instead of going to the plain create form, where the page is that form. */
  press?: () => void;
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
            : press
              ? press()
              : void navigate({ to: `${config.route}/new` })
        }
      >
        New
      </button>
      {adding && Creator && (
        <Suspense fallback={null}>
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
  press,
}: {
  config: ModelConfig;
  metadata: ViewMetadata;
  press?: () => void;
}) {
  const host = useRecordFrameHost("create");
  if (!host || !canCreate(metadata)) return null;
  return createPortal(
    <CreateButton config={config} metadata={metadata} press={press} />,
    host,
  );
}
