import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { BacktestRunsTable } from "./backtest-runs-table";
import "@/styles/globals.css";

it("keeps the collapsed and expanded digest beside the engine without overlap", async () => {
	const runId = "6599e3c1069fac0c1b75849dc44b3635d8867cc84e2e064b72bacbfc3b806ba0";
	const run = {
		runId,
		strategyId: "strat-n3-alpha",
		strategyName: "动量质量 v3.3",
		strategyVersion: "33",
		mode: "backtest",
		status: "completed",
		startedAt: "2026-06-05T09:00:00Z",
		completedAt: "2026-06-05T09:02:00Z",
		startDate: "2026-04-13",
		endDate: "2026-06-05",
		errorMessage: "",
		parentRunId: "",
		benchmarkReturn: null,
		progressPct: 100,
		currentStep: "completed",
		completedDays: 40,
		totalDays: 40,
	};
	const select = vi.fn();
	render(
		<div style={{ width: 782 }}>
			<BacktestRunsTable
				rows={[run]}
				selectedRunId={null}
				compareIds={[]}
				compareAtCapacity={false}
				status="active"
				search=""
				onSelectRun={select}
				onToggleCompare={vi.fn()}
				onDeleteRun={undefined}
			/>
		</div>,
	);
	await document.fonts.ready;
	const toggle = screen.getByTitle(runId);
	const engine = screen.getByText("Track 2 写实");
	function checkGeometry(item: HTMLElement) {
		const box = item.getBoundingClientRect();
		const next = engine.getBoundingClientRect();
		expect(box.width).toBeGreaterThan(0);
		expect(next.width).toBeGreaterThan(0);
		expect(box.right).toBeLessThanOrEqual(next.left);
	}
	checkGeometry(toggle);
	fireEvent.click(toggle);
	checkGeometry(toggle);
	checkGeometry(screen.getByText(runId));
	checkGeometry(screen.getByRole("button", { name: "复制完整标识" }));
	expect(select).not.toHaveBeenCalled();
});
