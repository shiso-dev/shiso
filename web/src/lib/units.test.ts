import { expect, it } from "vitest";
import { duration, fileSize, measure, percent, roundUp, sizeOf } from "./units";

const GB = 1024 ** 3;

it("shows no unit a person does not read", () => {
  expect(measure(124, "‰")).toBe("12%");
  expect(measure(4, "‰")).toBe("0.4%");
  expect(measure(152, "×0.01")).toBe("1.52");
  expect(measure(9.9 * GB, "bytes")).toBe("9.9 GB");
  expect(measure(2.5 * 1024 ** 2, "bytes/s")).toBe("2.5 MB/s");
  expect(measure(0, "bytes")).toBe("0 KB");
  expect(measure(512, "bytes/s")).toBe("0.5 KB/s");
  expect(measure(1234.4, "")).toBe("1,234");
  expect(measure(212.6, "ms")).toBe("213 ms");
});

it("writes a share in the unit of the whole", () => {
  expect(sizeOf(9.9 * GB, 16 * GB)).toBe("9.9 of 16 GB");
  expect(sizeOf(184 * GB, 200 * GB)).toBe("184 of 200 GB");
  expect(fileSize(500)).toBe("500 bytes");
});

it("rounds a percentage and a time", () => {
  expect(percent(62.4)).toBe("62%");
  expect(duration(41 * 86400 + 5)).toBe("41 days");
  expect(duration(3600 * 5 + 120)).toBe("5 h 2 min");
  expect(duration(30)).toBe("0 min");
});

it("ends a chart at a round number of the unit that is shown", () => {
  expect(roundUp(312, "‰")).toBe(400);
  expect(roundUp(9.9 * GB, "bytes")).toBe(10 * GB);
  expect(roundUp(230, "ms")).toBe(400);
  expect(roundUp(0, "ms")).toBe(1);
});
