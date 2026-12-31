import { fields, text, type FieldProps } from "./Fields";
import { SaidBox, useServerWords } from "./ServerSaid";
import styles from "./Views.module.css";

/** Why the server refused, in its box. The value is the server's name; its words come by the one
 * address for them. */
function ServerReason({ value, record }: FieldProps) {
  const { data } = useServerWords(text(record.id), text(record.updated_at));
  if (!data) return null;
  return (
    <>
      {/* a check that the server refused has itself succeeded: the page has to say so */}
      {data.result === "refused" && (
        <p role="alert" className={styles.notice}>
          The server refused.
        </p>
      )}
      {data.reason && (
        <SaidBox server={text(value)} service={data.service}>
          {data.reason}
        </SaidBox>
      )}
    </>
  );
}
fields.add("server_reason", ServerReason);
