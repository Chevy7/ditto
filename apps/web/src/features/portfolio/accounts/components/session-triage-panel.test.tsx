import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { PaperExecutionReceipt, PaperReconciliation } from "../../api/paper-accounts";
import { type PaperRefusalEvidence, SessionTriagePanel, triagePaperExecution } from "./session-triage-panel";

function execution(overrides: Partial<PaperExecutionReceipt>): PaperExecutionReceipt {
	return {
		execution_id: "paper-execution:test",
		fill: null,
		idempotency_key: "operate-test",
		ledger_event_id: null,
		market_source: "operator-snapshot",
		order_id: "paper-order:test",
		order_status: "submitted",
		reality_status: "deferred",
		reason: null,
		request_hash: "paper-request:sha256:test",
		status: "created",
		...overrides,
	};
}

const filledExecution = execution({
	execution_id: "paper-execution:filled",
	fill: {
		assumption_hash: "fill-assumption:sha256:1",
		commission: 5,
		direction: "buy",
		event_time: "2026-09-04T15:00:00+08:00",
		fill_id: "paper-fill:1",
		fill_price: 10.01,
		instrument_id: 600519,
		market_lineage_hash: "market-lineage:sha256:1",
		market_snapshot_hash: "market-snapshot:sha256:1",
		order_id: "paper-order:filled",
		quantity: 100,
		reference_price: 10,
		settlement_date: "2026-09-07",
		slippage: 1,
		tax: 0,
		total_cost: 5.01,
		trade_date: "2026-09-04",
		transfer_fee: 0.01,
	},
	idempotency_key: "operate-filled",
	ledger_event_id: "account-event:filled-1",
	order_id: "paper-order:filled",
	order_status: "filled",
	reality_status: "filled",
});

const unledgeredExecution = execution({
	execution_id: "paper-execution:unledgered",
	fill: filledExecution.fill,
	idempotency_key: "operate-unledgered",
	ledger_event_id: null,
	order_id: "paper-order:unledgered",
	reality_status: "filled",
});

const deferredExecution = execution({
	execution_id: "paper-execution:deferred",
	idempotency_key: "operate-deferred",
	order_id: "paper-order:deferred",
	reason: "limit_up_no_buy",
});

const rejectedExecution = execution({
	execution_id: "paper-execution:rejected",
	idempotency_key: "operate-rejected",
	order_id: "paper-order:rejected",
	order_status: "rejected",
	reality_status: "rejected",
	reason: "insufficient_position",
});

const balancedReconciliation: PaperReconciliation = {
	balanced: true,
	checksum: "paper-eod:sha256:1",
	fill_count: 2,
	ledger_fill_count: 2,
	order_count: 4,
	reconciled_at: "2026-09-04T16:00:00+08:00",
	reconciliation_id: "paper-reconciliation:1",
	session_id: "paper-s-1",
	trade_date: "2026-09-04",
};

const unbalancedReconciliation: PaperReconciliation = {
	...balancedReconciliation,
	balanced: false,
	ledger_fill_count: 1,
};

const refusal: PaperRefusalEvidence = {
	sessionId: "paper-s-1",
	orderId: "paper-order:refused",
	code: "PAPER_CONFLICT",
	detail: "ETF allocation orders require execution-time target and market checks",
};

describe("triagePaperExecution", () => {
	it("classifies each execution from server-read fields only", () => {
		expect(triagePaperExecution(filledExecution)).toBe("ledgered");
		expect(triagePaperExecution(unledgeredExecution)).toBe("missing_ledger_receipt");
		expect(triagePaperExecution(deferredExecution)).toBe("deferred");
		expect(triagePaperExecution(rejectedExecution)).toBe("rejected");
	});
});

describe("SessionTriagePanel", () => {
	it("renders every execution with cause and next step plus the session summary", () => {
		render(
			<SessionTriagePanel
				executions={[filledExecution, unledgeredExecution, deferredExecution, rejectedExecution]}
				reconciliation={null}
				refusal={null}
				sessionStatus="running"
				governedEtf={false}
			/>,
		);

		expect(
			screen.getByText(/未执行 2 · 回执丢失 1 · 已入账 1 · 服务端拒绝 0 · 日终对账：尚未执行/u),
		).toBeInTheDocument();
		// 每笔执行一行：订单号 + 原因（或成交）+ 分类徽标 + 下一步。
		expect(screen.getByText("订单 paper-order:filled")).toBeInTheDocument();
		expect(screen.getByText("订单 paper-order:unledgered")).toBeInTheDocument();
		expect(screen.getByText("订单 paper-order:deferred")).toBeInTheDocument();
		expect(screen.getByText("订单 paper-order:rejected")).toBeInTheDocument();
		expect(screen.getByText("原因：limit_up_no_buy")).toBeInTheDocument();
		expect(screen.getByText("原因：insufficient_position")).toBeInTheDocument();
		expect(screen.getAllByText("BUY 100 @ 10.01")).toHaveLength(2);
		expect(screen.getByText("已入账")).toBeInTheDocument();
		expect(screen.getByText("回执丢失")).toBeInTheDocument();
		expect(screen.getAllByText(/未执行（推迟）/u)).toHaveLength(1);
		expect(screen.getAllByText(/未执行（拒绝）/u)).toHaveLength(1);
		// 下一步文案逐类给出可执行指引。
		expect(screen.getByText(/下一步：执行与账本事件一一对应，无需恢复动作。/u)).toBeInTheDocument();
		expect(screen.getByText(/点上方「恢复账本缺口」补齐，补齐前新订单 fail closed。/u)).toBeInTheDocument();
		expect(
			screen.getByText(
				/以相同或修正后的条件再次提交是一笔新订单（可能真实成交），仅响应丢失后的重试按幂等键重放不重复写入。/u,
			),
		).toBeInTheDocument();
		expect(screen.getByText(/按原因修正数量或持仓后，以新草稿重新提交。/u)).toBeInTheDocument();
		// 日终对账行：未执行状态给出运行指引。
		expect(screen.getByText(/日终对账尚未执行；收盘后点上方「日终对账」核验成交与账本一一对应。/u)).toBeInTheDocument();
	});

	it("keeps the deterministic persistence order of the executions read", () => {
		render(
			<SessionTriagePanel
				executions={[deferredExecution, filledExecution]}
				reconciliation={null}
				refusal={null}
				sessionStatus="running"
				governedEtf={false}
			/>,
		);
		const first = screen.getByText("订单 paper-order:deferred");
		const second = screen.getByText("订单 paper-order:filled");
		expect(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING).not.toBe(0);
	});

	it("renders the refusal evidence row with the structured code and next step", () => {
		render(
			<SessionTriagePanel
				executions={[filledExecution]}
				reconciliation={balancedReconciliation}
				refusal={refusal}
				sessionStatus="running"
				governedEtf={false}
			/>,
		);

		expect(screen.getByText(/未执行 0 · 回执丢失 0 · 已入账 1 · 服务端拒绝 1 · 日终对账：平衡/u)).toBeInTheDocument();
		expect(screen.getByText("订单 paper-order:refused")).toBeInTheDocument();
		expect(screen.getByText(/证据：［PAPER_CONFLICT］/u)).toBeInTheDocument();
		expect(
			screen.getByText(/本次提交被服务端拒绝，未写入执行记录；按原因修正后以新草稿重新提交，不会重复写入。/u),
		).toBeInTheDocument();
	});

	it("routes governed-session refusals and retries back to the ETF review surface", () => {
		render(
			<SessionTriagePanel
				executions={[deferredExecution]}
				reconciliation={null}
				refusal={refusal}
				sessionStatus="running"
				governedEtf
			/>,
		);

		expect(screen.getByText(/人工条件模拟订单对受管会话 fail-closed；请回 ETF 配置复盘执行。/u)).toBeInTheDocument();
		expect(
			screen.getByText(/撮合条件未满足而推迟；执行由 ETF 交接链写入，重试与修正回 ETF 配置复盘执行。/u),
		).toBeInTheDocument();
	});

	it("keeps recovery guidance honest for paused sessions", () => {
		render(
			<SessionTriagePanel
				executions={[]}
				reconciliation={null}
				refusal={refusal}
				sessionStatus="paused"
				governedEtf={false}
			/>,
		);

		expect(
			screen.getByText(/会话已暂停，新订单 fail closed；「恢复账本缺口」与「日终对账」仍可执行。/u),
		).toBeInTheDocument();
	});

	it("states balanced and unbalanced EOD verdicts with the exact counts", () => {
		const { rerender } = render(
			<SessionTriagePanel
				executions={[filledExecution, unledgeredExecution]}
				reconciliation={balancedReconciliation}
				refusal={null}
				sessionStatus="running"
				governedEtf={false}
			/>,
		);
		expect(screen.getByText(/日终对账平衡：2\/2 笔成交已入账，账本与执行一一对应。/u)).toBeInTheDocument();

		rerender(
			<SessionTriagePanel
				executions={[filledExecution, unledgeredExecution]}
				reconciliation={unbalancedReconciliation}
				refusal={null}
				sessionStatus="running"
				governedEtf={false}
			/>,
		);
		expect(
			screen.getByText(/日终对账不平衡：1\/2 笔成交已入账；先点「恢复账本缺口」补齐，再重新运行「日终对账」。/u),
		).toBeInTheDocument();
		expect(screen.getByText(/回执丢失 1/u)).toBeInTheDocument();
	});

	it("shows an honest empty state before any execution exists", () => {
		render(
			<SessionTriagePanel
				executions={[]}
				reconciliation={null}
				refusal={null}
				sessionStatus="running"
				governedEtf={false}
			/>,
		);
		expect(screen.getByText("尚无执行记录；分诊从第一笔提交开始。")).toBeInTheDocument();
		expect(
			screen.getByText(/未执行 0 · 回执丢失 0 · 已入账 0 · 服务端拒绝 0 · 日终对账：尚未执行/u),
		).toBeInTheDocument();
	});
});
