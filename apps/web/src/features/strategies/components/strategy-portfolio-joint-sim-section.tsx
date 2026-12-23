import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { DittoDateInput } from "@/components/ui/ditto-date-input";
import type { JointCashSimulationViewModel } from "../model/joint-cash-simulation-vm";
import { formatPct, formatSignedPct } from "./strategy-portfolio-analytics-section";

const INPUT_CLS =
	"h-8 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-canvas) px-2 font-data text-xs text-(--text-primary)";

export interface StrategyPortfolioJointSimSectionProps {
	readonly jointStartDate: string;
	readonly onJointStartDateChange: (value: string) => void;
	readonly jointEndDate: string;
	readonly onJointEndDateChange: (value: string) => void;
	readonly jointHedgeProduct: "" | "IF" | "IC" | "IM" | "IH";
	readonly onJointHedgeProductChange: (value: "" | "IF" | "IC" | "IM" | "IH") => void;
	readonly jointEnableGc001: boolean;
	readonly onJointEnableGc001Change: (value: boolean) => void;
	readonly jointPending: boolean;
	readonly jointResultVm: JointCashSimulationViewModel | null;
	readonly onRunJointSim: () => void;
}

export function StrategyPortfolioJointSimSection({
	jointStartDate,
	onJointStartDateChange,
	jointEndDate,
	onJointEndDateChange,
	jointHedgeProduct,
	onJointHedgeProductChange,
	jointEnableGc001,
	onJointEnableGc001Change,
	jointPending,
	jointResultVm,
	onRunJointSim,
}: StrategyPortfolioJointSimSectionProps) {
	return (
		<section
			data-testid="portfolio-joint-cash-sim-panel"
			className="space-y-3 border-t border-(--border-subtle) pt-3 text-xs"
		>
			<div className="flex flex-wrap items-end justify-between gap-2">
				<div>
					<h3 className="text-sm font-semibold text-(--text-primary)">
						联合资金池 Track 2 轧差回测（含 GC001 闲置资金逆回购 &amp; 股指期货 Beta 对冲）
					</h3>
					<p className="mt-0.5 text-(--text-secondary)">
						所有成员策略共用单一现金/持仓池，同日反向买卖先内部轧差后再计真实历史印花税、佣金与滑点。
					</p>
				</div>
				<div className="flex flex-wrap items-end gap-2">
					<div className="grid gap-1 text-(--text-secondary)">
						<span>开始日</span>
						<DittoDateInput ariaLabel="联合仿真开始日" value={jointStartDate} onChange={onJointStartDateChange} />
					</div>
					<div className="grid gap-1 text-(--text-secondary)">
						<span>截止日</span>
						<DittoDateInput ariaLabel="联合仿真截止日" value={jointEndDate} onChange={onJointEndDateChange} />
					</div>
					<label className="grid gap-1 text-(--text-secondary)">
						期指 Beta 中性对冲
						<select
							aria-label="股指期货对冲品种"
							data-testid="portfolio-joint-hedge-select"
							value={jointHedgeProduct}
							onChange={(e) => onJointHedgeProductChange(e.currentTarget.value as "" | "IF" | "IC" | "IM" | "IH")}
							className={`${INPUT_CLS} w-32`}
						>
							<option value="">纯多头不对冲</option>
							<option value="IF">IF (沪深300)</option>
							<option value="IC">IC (中证500)</option>
							<option value="IM">IM (中证1000)</option>
							<option value="IH">IH (上证50)</option>
						</select>
					</label>
					<div className="flex h-8 items-center">
						<DittoCheckbox
							checked={jointEnableGc001}
							onCheckedChange={onJointEnableGc001Change}
							label="GC001 逆回购生息"
							testId="portfolio-joint-gc001-toggle"
						/>
					</div>
					<Button
						type="button"
						size="sm"
						disabled={jointPending}
						data-testid="portfolio-run-joint-sim-btn"
						onClick={onRunJointSim}
					>
						{jointPending ? "联合资金池回测中…" : "运行联合轧差仿真"}
					</Button>
				</div>
			</div>

			{jointResultVm && (
				<dl
					data-testid="portfolio-joint-sim-result"
					className="grid grid-cols-2 gap-3 border-y border-(--border-subtle) py-2.5 font-data tabular-nums sm:grid-cols-5"
				>
					<div>
						<dt className="font-sans text-xs text-(--text-tertiary)">真实省费 / 净值增益</dt>
						<dd className="mt-0.5 text-sm font-semibold text-(--status-ok-fg)">
							¥{jointResultVm.realizedNettingSavingsCny.toLocaleString("en-US", { maximumFractionDigits: 2 })} (
							{jointResultVm.nettingAlphaBps >= 0 ? "+" : ""}
							{jointResultVm.nettingAlphaBps.toFixed(1)} bps)
						</dd>
					</div>
					<div>
						<dt className="font-sans text-xs text-(--text-tertiary)">毛换手 → 净换手</dt>
						<dd className="mt-0.5 text-sm font-semibold text-(--text-primary)">
							{formatPct(jointResultVm.grossTurnover)} → {formatPct(jointResultVm.netTurnover)}
						</dd>
					</div>
					<div>
						<dt className="font-sans text-xs text-(--text-tertiary)">轧差后累计收益 / 夏普</dt>
						<dd className="mt-0.5 text-sm font-semibold text-(--text-primary)">
							{formatSignedPct(jointResultVm.nettedTotalReturn)} · {jointResultVm.nettedSharpe.toFixed(2)}
						</dd>
					</div>
					<div>
						<dt className="font-sans text-xs text-(--text-tertiary)">GC001 闲置逆回购收益</dt>
						<dd className="mt-0.5 text-sm font-semibold text-(--text-primary)">
							¥{jointResultVm.gc001RepoIncomeCny.toLocaleString("en-US", { maximumFractionDigits: 2 })}
							{jointResultVm.gc001RealRateCoverageRatio > 0 && (
								<span className="ml-1.5 text-xs font-normal text-(--text-secondary)">
									真实利率覆盖 {formatPct(jointResultVm.gc001RealRateCoverageRatio)}
								</span>
							)}
						</dd>
					</div>
					<div>
						<dt className="font-sans text-xs text-(--text-tertiary)">期指对冲 Beta / 保证金</dt>
						<dd className="mt-0.5 text-sm font-semibold text-(--text-primary)">
							{jointResultVm.realizedHedgedBeta !== null
								? `β ${jointResultVm.realizedUnhedgedBeta?.toFixed(2) ?? "—"}→${jointResultVm.realizedHedgedBeta.toFixed(2)}`
								: "未启用对冲"}
							{jointResultVm.peakLockedFuturesMarginCny > 0 && (
								<span className="ml-1.5 text-xs font-normal text-(--text-secondary)">
									峰值冻结 ¥
									{jointResultVm.peakLockedFuturesMarginCny.toLocaleString("en-US", {
										maximumFractionDigits: 0,
									})}
								</span>
							)}
							{jointResultVm.marginCallCount > 0 && (
								<span className="ml-1.5 text-xs font-medium text-(--status-danger-fg)">
									追保 {jointResultVm.marginCallCount} 次
								</span>
							)}
						</dd>
					</div>
				</dl>
			)}
		</section>
	);
}
