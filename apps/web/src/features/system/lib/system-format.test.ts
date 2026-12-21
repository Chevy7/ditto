import { describe, expect, it } from "vitest";
import {
	formatDurationMs,
	formatIsoShort,
	formatMiB,
	parseScheduleMinutes,
	statusBadgeVariant,
	statusLabelZh,
} from "./system-format";

describe("system-format helpers", () => {
	it("formats bytes, durations, timestamps, schedule minutes, and localized statuses", () => {
		expect(formatMiB(1_048_576)).toBe("1.0 MiB");
		expect(formatDurationMs(null)).toBe("—");
		expect(formatDurationMs(420)).toBe("420ms");
		expect(formatDurationMs(2350)).toBe("2.35s");
		expect(formatIsoShort(null)).toBe("—");
		expect(formatIsoShort("not-a-date")).toBe("not-a-date");
		expect(formatIsoShort("2026-10-16T08:45:00+08:00")).toContain("10");

		expect(parseScheduleMinutes("17:30", "wave1")).toBe(17 * 60 + 30);
		expect(parseScheduleMinutes("invalid", "wave4")).toBe(8 * 60 + 45);
		expect(parseScheduleMinutes("03:00", "unknown")).toBe(12 * 60);

		expect(statusBadgeVariant("healthy")).toBe("healthy");
		expect(statusBadgeVariant("critical")).toBe("critical");
		expect(statusBadgeVariant("degraded")).toBe("warning");
		expect(statusBadgeVariant("idle")).toBe("idle");

		expect(statusLabelZh("ready")).toBe("就绪");
		expect(statusLabelZh("degraded")).toBe("降级");
		expect(statusLabelZh("custom_code")).toBe("custom_code");
	});
});
