import { ApiError, endSessionOn } from "../../api/client";

/** Saves a response as a file, under the name the server gave it. */
export async function saveFile(response: Response, name: string) {
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  try {
    const link = document.createElement("a");
    link.href = url;
    link.download =
      response.headers
        .get("Content-Disposition")
        ?.match(/filename="([^"]+)"/)?.[1] ?? name;
    document.body.append(link);
    link.click();
    link.remove();
  } finally {
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}

export async function exportCSV(model: string, params: URLSearchParams) {
  const query = new URLSearchParams(params);
  for (const key of [...query.keys()]) {
    if (
      ["cursor", "start", "expanded"].includes(key) ||
      key.startsWith("group_cursor.") ||
      key.startsWith("group_start.")
    )
      query.delete(key);
  }
  const response = await fetch(
    `/api/v1/exports/${encodeURIComponent(model)}?${query}`,
    {
      credentials: "same-origin",
      mode: "same-origin",
    },
  );
  await endSessionOn(response);
  if (!response.ok)
    throw new ApiError(
      response.status,
      await response.json().catch(() => null),
    );
  await saveFile(response, "export.csv");
  const limit = Number(
    response.headers.get("X-Export-Row-Limit"),
  ).toLocaleString("en-GB"); // the setting base.export_row_limit, sent by the server
  return response.headers.get("X-Export-Truncated") === "true"
    ? `Export limited to ${limit} rows. Narrow the list to export more.`
    : "CSV export downloaded.";
}
