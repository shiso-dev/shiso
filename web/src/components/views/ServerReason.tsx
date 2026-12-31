import { fields, text, type FieldProps } from "./Fields";
import { SaidBox, useServerWords } from "./ServerSaid";

/** Why the server refused, in its box. The value is the server's name; its words come by the one
 * address for them. */
function ServerReason({ value, record }: FieldProps) {
  const { data } = useServerWords(text(record.id), text(record.updated_at));
  if (!data?.reason) return null;
  return (
    <SaidBox server={text(value)} service={data.service}>
      {data.reason}
    </SaidBox>
  );
}
fields.add("server_reason", ServerReason);
