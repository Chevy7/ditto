import { Link, useRouter } from "@tanstack/react-router";
import { PreTrade1RCalculator } from "@/components/data";
import { Button } from "@/components/ui/button";
import {
	formatPlanProgressShort,
	type missingSignalPackage,
	type SignalPlanDetailResponse,
	useSignalPlansProgress,
} from "@/entities/account";
import { instrumentCaption, useInstrumentLabels } from "@/entities/instrument";
import { signalHref, signalSearch } from "../model/signal-receipt";
import type { SignalPlanParams } from "../model/signals-view-model";
import type { SignalsAccountOption } from "./signals-header";

export interface SignalsEmptyStateProps {
	readonly signalDate: string;
	readonly accounts: readonly SignalsAccountOption[];
	readonly liveDate: string | undefined;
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

// Same latest-plan index as the live navigation badge. Never mount it for historical clocks.
function OpenSignals({ accounts, date }: { accounts: readonly SignalsAccountOption[]; date: string }) {
	const router = useRouter({ warn: false });
	const { plans, query } = useSignalPlansProgress();
	const prior = plans.filter(
		(p) =>
			p.signal_date <= date &&
			p.status !== "vetoed" &&
			(p.progress.confirmed_pending_shares > 0 ||
				(p.progress.actionable_remaining_shares ?? p.progress.remaining_shares) > 0),
	);
	const labels = useInstrumentLabels(
		query.isSuccess && query.fetchStatus === "idle" ? prior.map((p) => p.instrument_id) : [],
	);
	if (query.fetchStatus === "paused") return <p role="status">离线，跨日计划核对已暂停。联网后将重新读取。</p>;
	if (query.isFetching || query.isPending) return <p role="status">正在查找跨日计划…</p>;
	if (!query.isSuccess)
		return (
			<p role="alert">
				跨日计划未更新。
				<button className="text-(--text-link) underline" type="button" onClick={() => void query.refetch()}>
					重读全部账户计划
				</button>
			</p>
		);
	const names = new Map(accounts.map((a) => [a.account_id, a.account_name]));
	if (!prior.length) return null;
	const priority = (p: SignalPlanDetailResponse) =>
		p.progress.booked_shares > 0 ? 0 : p.progress.confirmed_pending_shares ? 1 : 2;
	prior.sort((a, b) => priority(a) - priority(b) || b.signal_date.localeCompare(a.signal_date));
	const row = (p: SignalPlanDetailResponse) => {
		const summary = (
			<>
				<span className="font-medium">{names.get(p.account_id) ?? p.account_id}</span>
				<span className="font-tabular">{p.signal_date}</span>
				<span>{p.side === "sell" ? "卖出" : "买入"}</span>
				<span className="font-tabular">{formatPlanProgressShort(p.progress)}</span>
				<span className="text-(--text-secondary)">
					{instrumentCaption(labels, p.instrument_id)} · v{p.plan_version}
				</span>
			</>
		);
		const lineClass = "flex flex-wrap items-baseline gap-x-3 py-2 text-sm";
		if (!p.signal_id || !names.has(p.account_id))
			return (
				<p key={p.plan_id} className={lineClass}>
					{summary} · {p.signal_id ? "原账户待核" : "原信号待核"}
				</p>
			);
		const search = signalSearch({
			mode: "verify",
			accountId: p.account_id,
			signalDate: p.signal_date,
			signalId: p.signal_id,
			planId: p.plan_id,
			version: p.plan_version,
		});
		const content = (
			<>
				{summary}
				<span className="ml-auto text-(--text-link) underline">核对原笔</span>
			</>
		);
		return router ? (
			<Link key={p.plan_id} className={lineClass} to="/portfolio/signals" search={search}>
				{content}
			</Link>
		) : (
			<a key={p.plan_id} className={lineClass} href={signalHref(search)}>
				{content}
			</a>
		);
	};
	return (
		<section aria-label="跨日计划" className="divide-y divide-(--border-subtle)">
			<h3 className="pb-1 text-sm font-medium">全部手工账户 · 有余量或待登记的计划 {prior.length} 笔</h3>
			{prior.slice(0, 3).map(row)}
			{prior.length > 3 && (
				<details>
					<summary className="cursor-pointer py-2 text-sm text-(--text-link)">再看 {prior.length - 3} 笔</summary>
					{prior.slice(3).map(row)}
				</details>
			)}
		</section>
	);
}

/**
 * Full-width centered V15 empty queue state (eliminates hanging 38% empty right pane)
 * with collapsible standalone 1R calculator clearly labeled as unlinked to signals.
 */
export function SignalsEmptyState({
	signalDate,
	accounts,
	liveDate,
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
			<div className="space-y-2 border-b border-(--border-subtle) pb-4">
				<h2 className="text-base font-semibold text-(--text-primary)">{signalDate} · 当前信号日未见信号包</h2>
				<p className="text-sm text-(--text-secondary)">{reason.label}</p>
				<div className="flex flex-wrap items-center gap-2 pt-2">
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

			{liveDate && <OpenSignals accounts={accounts} date={liveDate} />}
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
