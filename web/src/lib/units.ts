/** The one place that turns a measured number into words a person reads. Numbers are stored as the
 * agent sends them (‰, bytes, seconds); these are never shown. */

const SIZES = ["bytes", "KB", "MB", "GB", "TB"];

/** One decimal where it says something: 9.9 and 0.4, but 16 and 184. */
function short(value: number): string {
  return value.toFixed(value < 100 ? 1 : 0).replace(/\.0$/, "");
}

function power(bytes: number): number {
  return Math.min(
    SIZES.length - 1,
    Math.floor(Math.log2(Math.max(1, bytes)) / 10),
  );
}

/** A measured amount, never in bytes: an idle disk or network reads "0 KB/s". */
function amount(bytes: number): string {
  return bytes < 1024 ? `${short(bytes / 1024)} KB` : fileSize(bytes);
}

export function fileSize(bytes: number): string {
  const unit = power(bytes);
  return `${short(bytes / 1024 ** unit)} ${SIZES[unit]}`;
}

/** "9.9 of 16 GB": both in the unit of the whole. */
export function sizeOf(used: number, total: number): string {
  const unit = power(total);
  return `${short(used / 1024 ** unit)} of ${fileSize(total)}`;
}

export function percent(value: number): string {
  return `${value < 10 ? short(value) : Math.round(value)}%`;
}

/** Whole days, or hours and minutes for less than two days. */
export function duration(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);
  if (hours >= 48) return `${Math.floor(hours / 24)} days`;
  if (hours > 0) return `${hours} h ${minutes % 60} min`;
  return `${minutes} min`;
}

/** A value of the metric catalogue, by the unit it is stored in. */
export function measure(value: number, unit: string): string {
  switch (unit) {
    case "‰":
      return percent(value / 10);
    case "×0.01":
      return (value / 100).toFixed(2);
    case "bytes":
      return amount(value);
    case "bytes/s":
      return `${amount(value)}/s`;
    case "s":
      return duration(value);
    default:
      return `${Math.round(value).toLocaleString("en-GB")} ${unit}`.trimEnd();
  }
}

/** A round number at or above `value` in the unit it is shown in, for the top of a chart. */
export function roundUp(value: number, unit: string): number {
  const scale =
    unit === "‰"
      ? 10
      : unit.startsWith("bytes")
        ? 1024 ** power(value)
        : unit === "×0.01"
          ? 100
          : 1;
  const shown = value / scale;
  if (shown <= 0) return scale;
  const ten = 10 ** Math.floor(Math.log10(shown));
  const step = [1, 2, 4, 5, 6, 8, 10].find((n) => n * ten >= shown) ?? 10;
  return step * ten * scale;
}
