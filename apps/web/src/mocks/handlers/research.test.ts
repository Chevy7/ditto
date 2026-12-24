import { beforeEach, describe, expect, it } from "vitest";
import { server } from "@/test/setup-msw";
import { backtestHandlers } from "./backtest";
import { portfolioHandlers } from "./portfolio";
import { researchHandlers } from "./research";

beforeEach(() => {
	server.use(...researchHandlers, ...backtestHandlers, ...portfolioHandlers);
});

describe("N3C default MSW handlers (research, backtest divergence, blind replay)", () => {
	it("supports full CRUD, filtering, and 404 semantics on /api/v1/research/study-drafts", async () => {
		const listRes = await fetch("/api/v1/research/study-drafts?preset_key=small-cap-quality-rev&month_query=26-09");
		expect(listRes.status).toBe(200);
		const listJson = (await listRes.json()) as { data: { drafts: { study_id: string }[] } };
		expect(listJson.data.drafts.length).toBeGreaterThanOrEqual(1);

		const missRes = await fetch("/api/v1/research/study-drafts?preset_key=no-such-preset");
		const missJson = (await missRes.json()) as { data: { drafts: unknown[] } };
		expect(missJson.data.drafts).toHaveLength(0);

		const get404 = await fetch("/api/v1/research/study-drafts/missing-id");
		expect(get404.status).toBe(404);

		const put404 = await fetch("/api/v1/research/study-drafts/missing-id", {
			method: "PUT",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({ validation_scope: "failed_only_2of3" }),
		});
		expect(put404.status).toBe(404);

		const createRes = await fetch("/api/v1/research/study-drafts", {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({
				study_id: "study-msw-crud",
				preset_key: "etf-slope-r2",
				formula: "ts_slope(etf.close, 20)",
				date_start: "2024-01-01",
				date_end: "2026-09-30",
				observation_months: ["2026-03", "2026-09"],
				active_month: "2026-03",
			}),
		});
		expect(createRes.status).toBe(201);

		const getRes = await fetch("/api/v1/research/study-drafts/study-msw-crud");
		expect(getRes.status).toBe(200);

		const putRes = await fetch("/api/v1/research/study-drafts/study-msw-crud", {
			method: "PUT",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({
				formula: "ts_slope(etf.close, 40)",
				regime_highlight: "急跌",
				ablated_months: ["2026-02"],
				observation_months: ["2026-03", "2026-06"],
				active_month: "2026-06",
				validation_scope: "failed_only_2of3",
			}),
		});
		expect(putRes.status).toBe(200);
		const putJson = (await putRes.json()) as {
			data: { validation_scope: string; scope_evaluation: { included_count: number; total_count: number } };
		};
		expect(putJson.data.validation_scope).toBe("failed_only_2of3");
		expect(putJson.data.scope_evaluation.included_count).toBe(2);
		expect(putJson.data.scope_evaluation.total_count).toBe(3);

		const delRes = await fetch("/api/v1/research/study-drafts/study-msw-crud", { method: "DELETE" });
		const delJson = (await delRes.json()) as { data: { deleted: boolean } };
		expect(delJson.data.deleted).toBe(true);
	});

	it("supports falsified hypotheses, comparison evidences, concentration ablation, and private notes", async () => {
		// Falsified hypotheses CRUD
		const fhList = await fetch("/api/v1/research/falsified-hypotheses");
		expect(fhList.status).toBe(200);

		const fhCreate = await fetch("/api/v1/research/falsified-hypotheses", {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({
				hypothesis_id: "fh-msw-1",
				formula: "cs_rank(eq.close)",
				universe_scope: "csi800",
				evidence_summary: "样本外集中度过高",
			}),
		});
		expect(fhCreate.status).toBe(201);

		const fhDel = await fetch("/api/v1/research/falsified-hypotheses/fh-msw-1", { method: "DELETE" });
		expect(((await fhDel.json()) as { data: { deleted: boolean } }).data.deleted).toBe(true);

		// Comparison evidences CRUD + filter
		const evCreate = await fetch("/api/v1/research/comparison-evidences", {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({
				evidence_id: "ev-msw-1",
				baseline_run_id: "bt-001",
				variant_run_id: "bt-002",
				active_tab: "compare",
				cursor_date: "2026-06-12",
				zoom_start: "2026-06-01",
				zoom_end: "2026-06-30",
				user_judgment: "保存默认证据",
			}),
		});
		expect(evCreate.status).toBe(201);

		const evList = await fetch("/api/v1/research/comparison-evidences?baseline_run_id=bt-001&variant_run_id=bt-002");
		const evJson = (await evList.json()) as { data: { evidences: { evidence_id: string }[] } };
		expect(evJson.data.evidences.some((e) => e.evidence_id === "ev-msw-1")).toBe(true);

		const evDel = await fetch("/api/v1/research/comparison-evidences/ev-msw-1", { method: "DELETE" });
		expect(((await evDel.json()) as { data: { deleted: boolean } }).data.deleted).toBe(true);

		// Concentration ablation with default & explicit months
		const abRes = await fetch("/api/v1/research/factors/concentration-ablation", {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({ top_k: 2 }),
		});
		expect(abRes.status).toBe(200);
		const abJson = (await abRes.json()) as {
			data: { ablation: { ablated_months: string[] }; q4_q5_inversions: unknown[] };
		};
		expect(abJson.data.ablation.ablated_months).toHaveLength(2);
		expect(abJson.data.q4_q5_inversions.length).toBeGreaterThanOrEqual(1);

		// Private notes CRUD + 404
		const pn404 = await fetch("/api/v1/research/private-notes/missing", {
			method: "PUT",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({ content: "x" }),
		});
		expect(pn404.status).toBe(404);

		const pnCreate = await fetch("/api/v1/research/private-notes", {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({
				note_id: "pn-msw-1",
				snapshot_as_of_date: "2026-09-18",
				subject_type: "factor_lab",
				subject_id: "small-cap",
				content: "初稿手记",
			}),
		});
		expect(pnCreate.status).toBe(201);

		const pnList = await fetch(
			"/api/v1/research/private-notes?snapshot_as_of_date=2026-09-18&subject_type=factor_lab&subject_id=small-cap",
		);
		const pnListJson = (await pnList.json()) as { data: { notes: { note_id: string }[] } };
		expect(pnListJson.data.notes.some((n) => n.note_id === "pn-msw-1")).toBe(true);

		const pnUpdate = await fetch("/api/v1/research/private-notes/pn-msw-1", {
			method: "PUT",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({ content: "修订手记" }),
		});
		expect(pnUpdate.status).toBe(200);

		const pnDel = await fetch("/api/v1/research/private-notes/pn-msw-1", { method: "DELETE" });
		expect(((await pnDel.json()) as { data: { deleted: boolean } }).data.deleted).toBe(true);
	});

	it("serves compare-divergence and full blind-replay lifecycle including 404 guards", async () => {
		const divRes = await fetch("/api/v1/backtests/compare-divergence?baseline_run_id=bt-001&variant_run_id=bt-002");
		expect(divRes.status).toBe(200);
		const divJson = (await divRes.json()) as { data: { analysis: { first_divergence_date: string } } };
		expect(divJson.data.analysis.first_divergence_date).toBe("2026-06-12");

		// 404 guards on unknown blind-replay session
		expect(
			(
				await fetch("/api/v1/portfolio/reviews/blind-replay/sessions/missing/step", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({ requested_step: 1 }),
				})
			).status,
		).toBe(404);
		expect(
			(
				await fetch("/api/v1/portfolio/reviews/blind-replay/sessions/missing/lock", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({ decision_step: 1, action: "hold" }),
				})
			).status,
		).toBe(404);
		expect(
			(await fetch("/api/v1/portfolio/reviews/blind-replay/sessions/missing/retry", { method: "POST" })).status,
		).toBe(404);

		// Create session with default bars, list, step forward, lock exit_all, retry
		const createRes = await fetch("/api/v1/portfolio/reviews/blind-replay/sessions", {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({
				session_id: "br-msw-1",
				account_id: "manual-a",
				trade_ref: "trd-1",
				instrument_id: 1000001,
				entry_bar_index: 2,
			}),
		});
		expect(createRes.status).toBe(201);

		const listRes = await fetch("/api/v1/portfolio/reviews/blind-replay/sessions");
		expect(listRes.status).toBe(200);

		const stepRes = await fetch("/api/v1/portfolio/reviews/blind-replay/sessions/br-msw-1/step", {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({ requested_step: 3, draft_action: "hold", draft_note: "先观望" }),
		});
		expect(stepRes.status).toBe(200);

		const lockRes = await fetch("/api/v1/portfolio/reviews/blind-replay/sessions/br-msw-1/lock", {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({ decision_step: 3, action: "exit_all", rationale: "跌破支撑" }),
		});
		const lockJson = (await lockRes.json()) as {
			data: { judgment_caliber: string; step_view: { revealed_outcome: { action_return_rate: number } } };
		};
		expect(lockJson.data.judgment_caliber).toBe("first_observation");
		expect(lockJson.data.step_view.revealed_outcome.action_return_rate).toBe(0);

		const retryRes = await fetch("/api/v1/portfolio/reviews/blind-replay/sessions/br-msw-1/retry", { method: "POST" });
		const retryJson = (await retryRes.json()) as { data: { judgment_caliber: string } };
		expect(retryJson.data.judgment_caliber).toBe("retry_practice");
	});
});
