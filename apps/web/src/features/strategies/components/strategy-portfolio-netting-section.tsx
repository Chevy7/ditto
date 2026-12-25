import { useMemo } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import type {
	JointCashSimulationResponse,
	NettedSignalItemResponse,
	NettedSymbolDetailResponse,
	StrategyPortfolioNettedSignalsResponse,
	StrategyPortfolioResponse,
} from "../api/strategy-portfolios";
import { mapJointCashSimulationDtoToViewModel } from "../model/joint-cash-simulation-vm";
import { formatPct } from "./strategy-portfolio-analytics-section";
import { StrategyPortfolioJointSimSection } from "./strategy-portfolio-joint-sim-section";

const INPUT_CLS =
	"h-8 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-2 font-data text-xs text-(--text-primary)";

export interface StrategyPortfolioNettingSectionProps {
	readonly portfolio: StrategyPortfolioResponse;
	readonly capitalCny: string;
	readonly onCapitalCnyChange: (value: string) => void;
	readonly signalDate: string;
	readonly onSignalDateChange: (value: string) => void;
	readonly persistNetted: boolean;
	readonly onPersistNettedChange: (value: boolean) => void;
	readonly nettedPending: boolean;
	readonly nettedResult: StrategyPortfolioNettedSignalsResponse | null;
	readonly onGenerateNettedSignals: () => void;
	readonly jointStartDate: string;
	readonly onJointStartDateChange: (value: string) => void;
	readonly jointEndDate: string;
	readonly onJointEndDateChange: (value: string) => void;
	readonly jointHedgeProduct: "" | "IF" | "IC" | "IM" | "IH";
	readonly onJointHedgeProductChange: (value: "" | "IF" | "IC" | "IM" | "IH") => void;
	readonly jointEnableGc001: boolean;
	readonly onJointEnableGc001Change: (value: boolean) => void;
	readonly jointPending: boolean;
	readonly jointResult: JointCashSimulationResponse | null;
	readonly onRunJointSim: () => void;
}

export function StrategyPortfolioNettingSection({
	portfolio,
	capitalCny,
	onCapitalCnyChange,
	signalDate,
	onSignalDateChange,
	persistNetted,
	onPersistNettedChange,
	nettedPending,
	nettedResult,
	onGenerateNettedSignals,
	jointStartDate,
	onJointStartDateChange,
	jointEndDate,
	onJointEndDateChange,
	jointHedgeProduct,
	onJointHedgeProductChange,
	jointEnableGc001,
	onJointEnableGc001Change,
	jointPending,
	jointResult,
	onRunJointSim,
}: StrategyPortfolioNettingSectionProps) {
	const symbolDetailColumns = useMemo<readonly DittoTableColumn<NettedSymbolDetailResponse>[]>(
		() => [
			{
				id: "symbol",
				header: "标的",
				alwaysVisible: true,
				sortable: true,
				sortKey: "ticker",
				render: (r) => (
					<div className="flex items-center gap-1.5">
						<span className="font-data font-medium text-(--text-primary)">{r.ticker}</span>
						<span className="text-(--text-secondary)">{r.name}</span>
					</div>
				),
			},
			{
				id: "current",
				header: "当前净权",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums">{formatPct(r.current_net_weight)}</span>,
			},
			{
				id: "target",
				header: "目标净权",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums">{formatPct(r.target_net_weight)}</span>,
			},
			{
				id: "grossBuySell",
				header: "毛买 / 毛卖",
				numeric: true,
				render: (r) => (
					<span className="font-data tabular-nums">
						{formatPct(r.gross_buy_weight)} / {formatPct(r.gross_sell_weight)}
					</span>
				),
			},
			{
				id: "offset",
				header: "内部对冲权重",
				numeric: true,
				alwaysVisible: true,
				sortable: true,
				sortKey: "offset_weight",
				render: (r) => (
					<span className="font-data font-medium text-(--status-ok-fg) tabular-nums">{formatPct(r.offset_weight)}</span>
				),
			},
			{
				id: "saved",
				header: "省下成交额 (¥)",
				numeric: true,
				alwaysVisible: true,
				sortable: true,
				sortKey: "saved_notional_cny",
				render: (r) => (
					<span className="font-data font-semibold text-(--brand-accent) tabular-nums">
						¥{r.saved_notional_cny.toLocaleString("en-US", { maximumFractionDigits: 0 })}
					</span>
				),
			},
		],
		[],
	);

	const nettedItemColumns = useMemo<readonly DittoTableColumn<NettedSignalItemResponse>[]>(
		() => [
			{
				id: "symbol",
				header: "标的",
				alwaysVisible: true,
				render: (r) => (
					<div className="flex items-center gap-1.5">
						<span className="font-data font-medium text-(--text-primary)">{r.ticker}</span>
						<span className="text-(--text-secondary)">{r.name}</span>
					</div>
				),
			},
			{
				id: "direction",
				header: "净方向",
				alwaysVisible: true,
				render: (r) => (
					<span className="rounded-(--radius-xs) border border-(--border-subtle) px-1.5 py-0.5 font-data text-xs uppercase">
						{r.direction}
					</span>
				),
			},
			{
				id: "weight",
				header: "总目标权重",
				numeric: true,
				alwaysVisible: true,
				render: (r) => <span className="font-data tabular-nums">{formatPct(r.target_weight)}</span>,
			},
			{
				id: "price",
				header: "参考价",
				numeric: true,
				render: (r) => <span className="font-data tabular-nums">{r.reference_price.toFixed(2)}</span>,
			},
			{
				id: "industry",
				header: "申万行业",
				render: (r) => <span>{r.industry || "—"}</span>,
			},
			{
				id: "flags",
				header: "执行预警",
				render: (r) => {
					const flags: string[] = [];
					if (r.is_suspended) flags.push("停牌");
					if (r.is_one_word_limit) flags.push("一字板");
					if (r.has_recent_unlock_30d) flags.push("30日解禁");
					return <span className="text-(--text-secondary)">{flags.length > 0 ? flags.join(" · ") : "正常"}</span>;
				},
			},
		],
		[],
	);

	return (
		<div className="space-y-4">
			<section
				aria-label="Wave 2 跨策略持仓净额轧差信号"
				data-testid="portfolio-netted-signals-panel"
				className="space-y-3 border-t border-(--border-subtle) pt-3 text-xs"
			>
				<div className="flex flex-wrap items-end justify-between gap-2">
					<div>
						<h3 className="text-sm font-semibold text-(--text-primary)">
							Wave 2 盘后跨策略净额轧差信号（{portfolio.name}）
						</h3>
						<p className="text-(--text-secondary)">
							汇总成员策略目标仓位并按标的执行内部对冲轧差，输出总目标信号包与省下成交额明细。
						</p>
					</div>
					<div className="flex flex-wrap items-end gap-2">
						<label className="grid gap-1 text-(--text-secondary)">
							组合总资金 (¥)
							<input
								type="number"
								min={10000}
								step={10000}
								value={capitalCny}
								onChange={(e) => onCapitalCnyChange(e.currentTarget.value)}
								className={`${INPUT_CLS} w-32 tabular-nums`}
							/>
						</label>
						<div className="grid gap-1 text-(--text-secondary)">
							<span>信号日（可留空取最新）</span>
							<DittoDateInput ariaLabel="信号日（可留空取最新）" value={signalDate} onChange={onSignalDateChange} />
						</div>
						<div className="flex h-8 items-center">
							<DittoCheckbox checked={persistNetted} onCheckedChange={onPersistNettedChange} label="保存合并结果" />
						</div>
						<Button
							type="button"
							size="sm"
							disabled={nettedPending}
							data-testid="portfolio-generate-netted-signals"
							onClick={onGenerateNettedSignals}
						>
							{nettedPending ? "计算净额轧差中…" : "触发 Wave 2 净额轧差信号"}
						</Button>
					</div>
				</div>

				{nettedResult && (
					<div data-testid="portfolio-netted-signals-result" className="space-y-3">
						<dl className="grid grid-cols-2 gap-3 border-y border-(--border-subtle) py-2.5 font-data tabular-nums sm:grid-cols-5">
							<div>
								<dt className="font-sans text-xs text-(--text-tertiary)">毛换手 (Gross)</dt>
								<dd className="mt-0.5 text-sm font-semibold text-(--text-primary)">
									{formatPct(nettedResult.gross_turnover)}
								</dd>
							</div>
							<div>
								<dt className="font-sans text-xs text-(--text-tertiary)">轧差后净换手 (Net)</dt>
								<dd className="mt-0.5 text-sm font-semibold text-(--text-primary)">
									{formatPct(nettedResult.net_turnover)}
								</dd>
							</div>
							<div>
								<dt className="font-sans text-xs text-(--status-ok-fg)">省下成交额 / 估算费税</dt>
								<dd
									data-testid="portfolio-netting-saved-cost"
									className="mt-0.5 text-sm font-semibold text-(--status-ok-fg)"
								>
									¥{nettedResult.netting_saved_cny.toLocaleString("en-US", { maximumFractionDigits: 0 })}
									<span className="ml-1.5 text-xs font-normal">
										(省费约 ¥
										{nettedResult.netting_saved_cost_cny.toLocaleString("en-US", {
											minimumFractionDigits: 2,
											maximumFractionDigits: 2,
										})}
										)
									</span>
								</dd>
							</div>
							<div>
								<dt className="font-sans text-xs text-(--text-tertiary)">轧差效率</dt>
								<dd className="mt-0.5 text-sm font-semibold text-(--brand-accent)">
									{(nettedResult.netting_efficiency_ratio * 100).toFixed(1)}%
								</dd>
							</div>
							<div>
								<dt className="font-sans text-xs text-(--text-tertiary)">信号日 → 执行日</dt>
								<dd className="mt-0.5 text-xs font-semibold text-(--text-primary)">
									{nettedResult.signal_date} → {nettedResult.intended_trade_date}
								</dd>
							</div>
						</dl>

						<DittoTable
							tableId="portfolio-netted-symbol-details"
							caption="逐标的跨策略内部对冲与省下成交额明细"
							rows={nettedResult.symbol_details}
							columns={symbolDetailColumns}
							getRowKey={(r) => String(r.instrument_id)}
							showPresetBar={false}
							emptyMessage="本次轧差无逐标的偏移明细。"
						/>

						<DittoTable
							tableId="portfolio-netted-signal-items"
							caption={`总目标净额信号包 (${nettedResult.package_id})`}
							rows={nettedResult.items}
							columns={nettedItemColumns}
							getRowKey={(r) => r.signal_id}
							showPresetBar={false}
							emptyMessage="本次轧差未产生可执行净额信号。"
						/>
					</div>
				)}
			</section>

			<StrategyPortfolioJointSimSection
				jointStartDate={jointStartDate}
				onJointStartDateChange={onJointStartDateChange}
				jointEndDate={jointEndDate}
				onJointEndDateChange={onJointEndDateChange}
				jointHedgeProduct={jointHedgeProduct}
				onJointHedgeProductChange={onJointHedgeProductChange}
				jointEnableGc001={jointEnableGc001}
				onJointEnableGc001Change={onJointEnableGc001Change}
				jointPending={jointPending}
				jointResultVm={jointResult ? mapJointCashSimulationDtoToViewModel(jointResult) : null}
				onRunJointSim={onRunJointSim}
			/>
		</div>
	);
}
