import { describe, expect, it } from "vitest";
import {
	ETF_EXCLUSION_REASON_LABELS,
	formatEtfExclusionReason,
	formatShortMd,
	formatSlopeR2,
	SLOPE_R2_UNIT,
} from "./slope-format";

describe("slope-format & ETF exclusion labels (local-240 V03 / M01)", () => {
	it("formats zero, missing, >=0.01, 6-decimal, and 91 near-zero non-zero slopes without scientific notation", () => {
		expect(SLOPE_R2_UNIT).toBe("20日对数斜率×R²/日");
		expect(formatSlopeR2(null)).toBe("—");
		expect(formatSlopeR2(undefined)).toBe("—");
		expect(formatSlopeR2(Number.NaN)).toBe("—");
		expect(formatSlopeR2(Number.POSITIVE_INFINITY)).toBe("—");
		expect(formatSlopeR2(0)).toBe("0");
		expect(formatSlopeR2(-0)).toBe("0");
		expect(formatSlopeR2(0.01234)).toBe("+0.0123");
		expect(formatSlopeR2(-0.02567)).toBe("−0.0257");
		expect(formatSlopeR2(0.003536)).toBe("+0.003536");
		expect(formatSlopeR2(0.003475)).toBe("+0.003475");
		expect(formatSlopeR2(0.003536)).not.toBe(formatSlopeR2(0.003475));

		// 91 distinct non-zero tiny slopes must never report "0" or scientific notation
		let misreportedZero = 0;
		for (let i = 1; i <= 91; i++) {
			const val = (i % 2 === 0 ? 1 : -1) * (i * 1e-8);
			const formatted = formatSlopeR2(val);
			if (formatted === "0") misreportedZero += 1;
			expect(formatted).not.toMatch(/e/i);
			expect(formatted).toBe(val > 0 ? "<+0.000001" : ">−0.000001");
		}
		expect(misreportedZero).toBe(0);
	});

	it("maps all 13 canonical ETF exclusion reason codes to Chinese labels", () => {
		const codes = [
			"non_etf_reit",
			"off_exchange_otc",
			"non_etf_lof_or_feeder",
			"non_etf_structured",
			"non_etf_closed_end",
			"orphan_bar_no_master",
			"listing_date_unverified",
			"not_yet_listed",
			"delisted",
			"category_unverified",
			"stale_quote_date",
			"missing_quote",
			"adj_quarantined",
		];
		for (const code of codes) {
			expect(ETF_EXCLUSION_REASON_LABELS[code]).toBeTruthy();
			expect(formatEtfExclusionReason(code)).toBe(ETF_EXCLUSION_REASON_LABELS[code]);
		}
		expect(formatEtfExclusionReason("non_etf_reit")).toBe("非 ETF（REIT）");
		expect(formatEtfExclusionReason("off_exchange_otc")).toBe("场外代码 (.OF)");
		expect(formatEtfExclusionReason("stale_quote_date")).toBe("旧行情");
		expect(formatShortMd("2026-11-27")).toBe("11-27");
	});
});
