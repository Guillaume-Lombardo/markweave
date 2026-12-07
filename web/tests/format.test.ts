import {
  formatBytes,
  formatDate,
  formatDuration,
  formatRecent,
} from "../src/format";

test.each([
  [0, "0 B"],
  [52, "52 B"],
  [1_024, "1 KB"],
  [15_575, "15.6 KB"],
  [1_000_000, "1 MB"],
  [1_000_000_000_000_000, "1,000 TB"],
])("formats %s bytes as %s", (bytes, result) => {
  expect(formatBytes(bytes)).toBe(result);
});

test.each([
  [18, "18 s"],
  [65, "65 s"],
  [1_800, "30 min"],
  [28_800, "8 h"],
])("formats %s seconds as %s", (seconds, result) => {
  expect(formatDuration(seconds)).toBe(result);
});

test("dates and recent timestamps are consistent", () => {
  const created = "2027-03-06T12:00:00Z";
  const now = Date.parse(created);
  expect(formatDate(created)).toBe("6 Mar 2027");
  expect(formatRecent(created, now - 60_000)).toBe("Just now");
  expect(formatRecent(created, now + 5 * 60_000)).toBe("5 min. ago");
  expect(formatRecent(created, now + 2 * 3600_000)).toBe("2 hr. ago");
  expect(formatRecent(created, now + 24 * 3600_000)).toBe("6 Mar 2027");
});
