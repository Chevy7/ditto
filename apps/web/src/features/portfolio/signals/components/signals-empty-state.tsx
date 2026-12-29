import { Link, useRouter } from "@tanstack/react-router";
import { PreTrade1RCalculator } from "@/components/data";
import { Button } from "@/components/ui/button";
import { DittoIcon } from "@/components/ui/ditto-icon";
import type { missingSignalPackage } from "@/entities/account";
import type { SignalPlanParams } from "../model/signals-view-model";

export interface SignalsEmptyStateProps {
	readonly reason: ReturnType<typeof missingSignalPackage>;
	readonly standaloneCalcOpen: boolean;
	readonly onToggleStandaloneCalc: (open: boolean) => void;
	readonly capital: string;
	readonly onCapitalChange: (val: string) => void;
	readonly riskPct: string;
	readonly onRiskPctChange: (val: string) => void;
	readonly standalonePlan: SignalPlanParams;
	readonly onUpdatePlanField: (field: keyof SignalPlanParams, val: string) => void;
}

/**
 * Full-width centered V15 empty queue state (eliminates hanging 38% empty right pane)
 * with collapsible standalone 1R calculator clearly labeled as unlinked to signals.
 */
export function SignalsEmptyState({
	reason,
	standaloneCalcOpen,
	onToggleStandaloneCalc,
	capital,
	onCapitalChange,
	riskPct,
	onRiskPctChange,
	standalonePlan,
	onUpdatePlanField,
}: SignalsEmptyStateProps) {
	const router = useRouter({ warn: false });
	return (
		<div className="mx-auto flex w-full max-w-3xl flex-col gap-4 px-6 py-10">
			<div className="space-y-2 border-b border-(--border-subtle) pb-6 text-center">
				<div className="mx-auto flex size-10 items-center justify-center rounded-full border border-(--border-subtle) bg-(--surface-canvas) text-(--text-secondary)">
					<DittoIcon name="lightning" size={18} />
				</div>
				<h2 className="text-base font-semibold text-(--text-primary)">当前信号日未见信号包</h2>
				<p className="text-sm text-(--text-secondary)">{reason.label}</p>
				<div className="flex flex-wrap items-center justify-center gap-2 pt-2">
					<Button asChild size="sm">
						{router ? (
							<Link to="/research/strategies">{reason.strategyAction}</Link>
						) : (
							<a href="/research/strategies">{reason.strategyAction}</a>
						)}
					</Button>
					<Button asChild size="sm" variant="outline">
						{router ? <Link to="/system">查看用途截止与只读诊断</Link> : <a href="/system">查看用途截止与只读诊断</a>}
					</Button>
				</div>
			</div>

			{standaloneCalcOpen ? (
				<div className="space-y-2">
					<div className="flex items-center justify-end">
						<Button size="sm" variant="secondary" onClick={() => onToggleStandaloneCalc(false)}>
							收起独立 1R 试算
						</Button>
					</div>
					<PreTrade1RCalculator
						standaloneMode
						capital={capital}
						onCapitalChange={onCapitalChange}
						riskPct={riskPct}
						onRiskPctChange={onRiskPctChange}
						entryPrice={standalonePlan.entry}
						onEntryPriceChange={(val) => onUpdatePlanField("entry", val)}
						stopPrice={standalonePlan.stop}
						onStopPriceChange={(val) => onUpdatePlanField("stop", val)}
						targetPrice={standalonePlan.target}
						onTargetPriceChange={(val) => onUpdatePlanField("target", val)}
					/>
				</div>
			) : (
				<div
					data-testid="signals-empty-1r-collapsed"
					className="flex flex-wrap items-center justify-between gap-2 border-y border-(--border-subtle) bg-(--surface-canvas) px-4 py-2.5 text-xs text-(--text-secondary)"
				>
					<span>当前信号日队列为空，已收起信号建议股数（不显示虚假仓位建议）。</span>
					<Button size="sm" variant="secondary" onClick={() => onToggleStandaloneCalc(true)}>
						展开独立 1R 试算
					</Button>
				</div>
			)}
		</div>
	);
}
