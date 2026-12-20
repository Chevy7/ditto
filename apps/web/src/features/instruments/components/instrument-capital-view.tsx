import { useEffect, useMemo, useState } from "react";
import { DittoTable, type DittoTableColumn } from "@/components/data";
import { ContextSection } from "@/components/domain";
import { IdentityText } from "@/components/ui/identity-text";
import { useQueryClockStore } from "@/features/shell";
import { shanghaiTodayIso } from "@/lib/format-market";
import type { CapitalProfile as CapitalProfileResponse } from "../api/capital-profile";
import { useCapitalProfile, useInstrumentDetail } from "../hooks/use-instrument-workspace";

function shiftIsoDays(isoDate: string, deltaDays: number): string {
	const base = new Date(`${isoDate}T00:00:00Z`);
	if (Number.isNaN(base.getTime())) return isoDate;
	base.setUTCDate(base.getUTCDate() + deltaDays);
	return base.toISOString().slice(0, 10);
}

type CapitalProfile = {
	readonly window: { readonly start: string; readonly end: string };
	readonly pledge_ratio?: CapitalProfileResponse["pledge_ratio"];
	readonly moneyflow: {
		readonly rows: ReadonlyArray<{ readonly trade_date: string; readonly net_mf_amount: number | null }>;
		readonly latest_trade_date: string | null;
		readonly data_coverage: CoverageInfo | null;
	};
	readonly top_list: {
		readonly rows: ReadonlyArray<{
			readonly trade_date: string;
			readonly reason: string;
			readonly net_amount: number | null;
		}>;
		readonly latest_trade_date: string | null;
		readonly data_coverage: CoverageInfo | null;
	};
	readonly top_inst: {
		readonly rows: ReadonlyArray<{
			readonly trade_date: string;
			readonly exalter: string;
			readonly side: string | null;
			readonly buy: number | null;
			readonly sell: number | null;
		}>;
		readonly latest_trade_date: string | null;
		readonly data_coverage: CoverageInfo | null;
	};
	readonly margin_trading: {
		readonly rows: ReadonlyArray<{
			readonly trade_date: string;
			readonly margin_buy_balance: number | null;
		}>;
		readonly latest_trade_date: string | null;
		readonly pending_trade_dates: readonly string[];
		readonly freshness_promise: string;
		readonly read_error: string | null;
		readonly data_coverage: CoverageInfo | null;
	};
};

type CoverageInfo = {
	readonly dataset: string;
	readonly status: string;
	readonly measured_end: string | null;
	readonly gaps: readonly string[];
};

function coverageTitle(coverage: CoverageInfo | null): string | undefined {
	if (!coverage) return undefined;
	return `${coverage.dataset} 覆盖 ${coverage.measured_end ?? "—"}（${coverage.status}）`;
}

function BlockShell({
	title,
	latest,
	latestLabel = "末端",
	coverage,
	children,
}: {
	title: string;
	latest: string | null;
	latestLabel?: string;
	coverage: CoverageInfo | null;
	children: React.ReactNode;
}) {
	return (
		<section aria-label={title} className="min-w-0 flex-1 basis-72" data-info-unit={`capital-block-${title}`}>
			<header className="flex items-baseline justify-between gap-2 border-b border-(--color-border-subtle) px-3 py-2">
				<h3 className="text-sm font-medium text-(--color-foreground)">{title}</h3>
				<span className="text-xs text-(--color-foreground-tertiary)" title={coverageTitle(coverage) ?? ""}>
					{latestLabel} {latest ?? "—"}
				</span>
			</header>
			<div className="max-h-72 overflow-auto p-3 text-xs leading-5 text-(--color-foreground-secondary)">{children}</div>
		</section>
	);
}

const pledgeClock = new Intl.DateTimeFormat("zh-CN", {
	dateStyle: "short",
	timeStyle: "medium",
	timeZone: "Asia/Shanghai",
	hourCycle: "h23",
});

function PledgeProfile({ profile }: { readonly profile: NonNullable<CapitalProfile["pledge_ratio"]> }) {
	const latest = profile.latest;
	const missing = !profile.read_error && (!latest || latest.report_date < profile.expected_report_date);
	return (
		<BlockShell title="股权质押" latestLabel="最近合格期" latest={latest?.report_date ?? null} coverage={null}>
			<p>截至 {profile.as_of_date} · 北京时间</p>
			<p>
				应核期 {profile.expected_report_date}
				{missing && " · 暂无合格值"}
			</p>
			{profile.read_error && <p>质押暂不可读。{profile.read_error}</p>}
			{latest && (
				<>
					<dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3">
						<dt>质押比例</dt>
						<dd>{(latest.pledge_ratio * 100).toFixed(2)}%</dd>
						<dt>实际观察</dt>
						<dd>
							<time dateTime={latest.observed_at}>{pledgeClock.format(new Date(latest.observed_at))}</time>
						</dd>
						<dt>合格可用</dt>
						<dd>
							<time dateTime={latest.available_at}>{pledgeClock.format(new Date(latest.available_at))}</time>
						</dd>
					</dl>
					<details className="mt-1">
						<summary className="cursor-pointer underline underline-offset-2">查看质押来源</summary>
						<p>
							快照 <IdentityText value={latest.source_snapshot_id} />
						</p>
						<p>
							版本 <IdentityText value={latest.data_version_id} />
						</p>
					</details>
				</>
			)}
		</BlockShell>
	);
}

function formatInstrumentDisplayCode(ticker: string, exchange?: string | null): string {
	if (ticker.includes(".") || !exchange) return ticker;
	const suffix = exchange === "SSE" ? "SH" : exchange === "SZSE" ? "SZ" : exchange === "BSE" ? "BJ" : exchange;
	return `${ticker}.${suffix}`;
}

export function InstrumentCapitalView({ id }: { readonly id: string }) {
	const rawClockAsOfDate = useQueryClockStore((s) => s.asOfDate);
	const clockAsOfDate = rawClockAsOfDate ?? shanghaiTodayIso();
	const clockPhase = useQueryClockStore((s) => s.phase);
	const clockMode = useQueryClockStore((s) => s.mode);
	const [startDate, setStartDate] = useState(() => shiftIsoDays(clockAsOfDate, -30));
	const [endDate, setEndDate] = useState(() => clockAsOfDate);
	const [includeExperimental, setIncludeExperimental] = useState(true);

	useEffect(() => {
		setEndDate(clockAsOfDate);
		setStartDate(shiftIsoDays(clockAsOfDate, -30));
	}, [clockAsOfDate]);

	const effectiveEndDate = endDate > clockAsOfDate ? clockAsOfDate : endDate;
	const effectiveStartDate = startDate > effectiveEndDate ? shiftIsoDays(effectiveEndDate, -30) : startDate;

	const detail = useInstrumentDetail(id);
	const assetClass = detail.data?.asset_class;
	const isEtf = assetClass === "etf";
	const query = useCapitalProfile(id, {
		startDate: effectiveStartDate,
		endDate: effectiveEndDate,
		allowExperimental: includeExperimental,
	});
	const profile = query.data as CapitalProfile | undefined;
	const seatOccurrences = new Map<string, number>();
	const etfFlowStats = useMemo(() => {
		if (!isEtf || !profile) return null;
		const rows = profile.moneyflow.rows;
		const totalNet = rows.reduce((acc, r) => acc + (r.net_mf_amount ?? 0), 0);
		const positiveDays = rows.filter((r) => (r.net_mf_amount ?? 0) > 0).length;
		return {
			sampleDays: rows.length,
			totalNetWan: totalNet,
			positiveDays,
			latestDate: profile.moneyflow.latest_trade_date ?? effectiveEndDate,
		};
	}, [effectiveEndDate, isEtf, profile]);
	// 个股完整资金画像；ETF 展示份额申赎与净申购流；其余类别提示不适用。
	const notApplicable = assetClass != null && assetClass !== "stock" && assetClass !== "etf";

	return (
		<div className="p-[var(--density-panel-padding)]">
			<ContextSection title={isEtf ? "ETF 份额申赎与资金流" : "资金画像"}>
				<div
					className="flex flex-wrap items-center gap-4 border-b border-(--color-border-subtle) p-3 text-xs text-(--color-foreground-tertiary)"
					data-info-unit="capital-profile-toolbar"
				>
					<span>
						QueryClock 截止日 <strong className="font-data text-(--color-foreground)">{clockAsOfDate}</strong> ·{" "}
						{clockPhase === "PRE_OPEN" ? "盘前" : "盘后"}
						{clockMode === "historical" ? "（历史回放严格 PIT 截断）" : ""}
					</span>
					<button
						type="button"
						disabled={query.isFetching || !includeExperimental || notApplicable}
						onClick={() => void query.refetch()}
						className="rounded-md border border-(--color-border-primary) px-2 py-1 disabled:opacity-50"
					>
						刷新资金画像
					</button>
					<label className="flex items-center gap-1.5">
						<input
							type="checkbox"
							checked={includeExperimental}
							onChange={(event) => setIncludeExperimental(event.currentTarget.checked)}
							data-testid="capital-experimental-toggle"
						/>
						含 experimental 数据
					</label>
					<label className="grid gap-1">
						开始日期
						<input
							type="date"
							max={clockAsOfDate}
							value={effectiveStartDate}
							onChange={(event) => setStartDate(event.currentTarget.value)}
							className="rounded-md border border-(--color-border-primary) bg-(--color-surface-1) px-2 py-1.5 text-sm text-(--color-foreground)"
						/>
					</label>
					<label className="grid gap-1">
						截至日期
						<input
							type="date"
							max={clockAsOfDate}
							value={effectiveEndDate}
							onChange={(event) => setEndDate(event.currentTarget.value)}
							className="rounded-md border border-(--color-border-primary) bg-(--color-surface-1) px-2 py-1.5 text-sm text-(--color-foreground)"
						/>
					</label>
				</div>

				{notApplicable && (
					<p className="p-3 text-xs text-(--color-foreground-tertiary)" data-testid="capital-not-applicable">
						资金画像适用于沪深个股及 ETF。
					</p>
				)}
				{isEtf && !query.isLoading && (
					<div
						data-testid="capital-etf-flow-panel"
						className="border-b border-(--color-border-subtle) bg-(--surface-strip) px-3 py-2.5 text-xs"
					>
						<div className="flex flex-wrap items-center justify-between gap-2">
							<span className="font-medium text-(--text-primary)">
								ETF 申赎份额与资金净流摘要（
								{detail.data ? formatInstrumentDisplayCode(detail.data.ticker, detail.data.exchange) : id}{" "}
								{detail.data?.name ?? ""}）
							</span>
							<span className="font-data text-(--text-tertiary)">
								窗口 {effectiveStartDate} ~ {effectiveEndDate} · 严格遵守 QueryClock PIT 截断
							</span>
						</div>
						<div className="mt-2 grid gap-3 sm:grid-cols-3 font-data tabular-nums">
							<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2.5 py-1.5">
								<div className="text-(--text-tertiary)">窗口净申购/资金净流</div>
								<div className="mt-0.5 text-sm font-semibold text-(--text-primary)">
									{etfFlowStats && etfFlowStats.sampleDays > 0
										? `${etfFlowStats.totalNetWan >= 0 ? "+" : ""}${etfFlowStats.totalNetWan.toFixed(1)} 万元`
										: "暂无日度申赎流样本"}
								</div>
							</div>
							<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2.5 py-1.5">
								<div className="text-(--text-tertiary)">净流入交易日占比</div>
								<div className="mt-0.5 text-sm font-semibold text-(--text-primary)">
									{etfFlowStats && etfFlowStats.sampleDays > 0
										? `${etfFlowStats.positiveDays} / ${etfFlowStats.sampleDays} 日`
										: "—"}
								</div>
							</div>
							<div className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) px-2.5 py-1.5">
								<div className="text-(--text-tertiary)">最近数据截止日</div>
								<div className="mt-0.5 text-sm font-semibold text-(--text-primary)">
									{etfFlowStats?.latestDate ?? effectiveEndDate}
								</div>
							</div>
						</div>
					</div>
				)}
				{!notApplicable && !includeExperimental && (
					<p className="p-3 text-xs text-(--color-foreground-tertiary)" data-testid="capital-experimental-required">
						勾选「含 experimental 数据」后展示资金画像。
					</p>
				)}
				{!notApplicable && includeExperimental && query.isLoading && (
					<p className="p-3 text-xs text-(--color-foreground-tertiary)">读取资金画像中</p>
				)}
				{query.isError && (
					<p className="p-3 text-xs text-(--color-foreground-tertiary)" data-testid="capital-profile-error">
						资金画像不可用：{String(query.error)}
					</p>
				)}
				{!notApplicable && includeExperimental && profile && (
					<div className="flex flex-wrap">
						<BlockShell
							title="逐日资金流"
							latest={profile.moneyflow.latest_trade_date}
							coverage={profile.moneyflow.data_coverage}
						>
							{profile.moneyflow.rows.length === 0 ? (
								<p>窗口内无资金流行（正常空或数据未覆盖）。</p>
							) : (
								<DittoTable
									tableId="instrument-capital-moneyflow"
									caption="逐日资金流"
									tableAriaLabel="逐日资金流"
									rows={profile.moneyflow.rows}
									columns={
										[
											{
												id: "trade_date",
												header: "交易日",
												sticky: true,
												alwaysVisible: true,
												sortKey: "trade_date",
												render: (r) => (
													<span className="font-data text-(--color-foreground-secondary)">{r.trade_date}</span>
												),
											},
											{
												id: "net_mf_amount",
												header: "净流入",
												numeric: true,
												sortKey: "net_mf_amount",
												render: (r) => `净流入 ${r.net_mf_amount == null ? "—" : `${r.net_mf_amount.toFixed(1)} 万元`}`,
											},
										] satisfies readonly DittoTableColumn<(typeof profile.moneyflow.rows)[number]>[]
									}
									getRowKey={(r) => r.trade_date}
									tbodyClassName="font-data"
									showPresetBar={false}
								/>
							)}
						</BlockShell>
						<BlockShell
							title="龙虎榜"
							latest={profile.top_list.latest_trade_date}
							coverage={profile.top_list.data_coverage}
						>
							{profile.top_list.rows.length === 0 ? (
								<p>窗口内无上榜事件（无事件≠漏页）。</p>
							) : (
								<ul className="grid gap-1.5">
									{profile.top_list.rows.map((row) => (
										<li key={`${row.trade_date}-${row.reason}`}>
											<span className="font-data text-(--color-foreground-tertiary)">{row.trade_date}</span>{" "}
											{row.reason} · 净买入 {row.net_amount == null ? "—" : `${(row.net_amount / 1e8).toFixed(2)} 亿元`}
										</li>
									))}
								</ul>
							)}
						</BlockShell>
						<BlockShell
							title="龙虎榜席位"
							latest={profile.top_inst.latest_trade_date}
							coverage={profile.top_inst.data_coverage}
						>
							{profile.top_inst.rows.length === 0 ? (
								<p>窗口内无席位明细（席位≠机构总仓位）。</p>
							) : (
								<ul className="grid gap-1.5">
									{profile.top_inst.rows.map((row) => {
										const line = JSON.stringify(row);
										const occurrence = (seatOccurrences.get(line) ?? 0) + 1;
										seatOccurrences.set(line, occurrence);
										return (
											<li key={`${line}:${occurrence}`}>
												<span className="font-data text-(--color-foreground-tertiary)">{row.trade_date}</span>{" "}
												{row.side === "0" ? "买" : "卖"} · {row.exalter}
											</li>
										);
									})}
								</ul>
							)}
						</BlockShell>
						<BlockShell
							title="两融"
							latest={profile.margin_trading.latest_trade_date}
							coverage={profile.margin_trading.data_coverage}
						>
							<p className="text-(--color-foreground-tertiary)">{profile.margin_trading.freshness_promise}</p>
							{profile.margin_trading.read_error && (
								<p data-testid="capital-margin-error">两融块读取失败(受限展示):{profile.margin_trading.read_error}</p>
							)}
							{profile.margin_trading.pending_trade_dates.length > 0 && (
								<p data-testid="capital-margin-pending">
									待补交易日：{profile.margin_trading.pending_trade_dates.join("、")}
								</p>
							)}
							{profile.margin_trading.rows.length === 0 ? (
								<p>窗口内无两融行（非两融标的或不覆盖）。</p>
							) : (
								<DittoTable
									tableId="instrument-capital-margin"
									caption="两融余额"
									tableAriaLabel="两融余额"
									className="mt-1.5"
									rows={profile.margin_trading.rows.slice(0, 10)}
									columns={
										[
											{
												id: "trade_date",
												header: "交易日",
												sticky: true,
												alwaysVisible: true,
												sortKey: "trade_date",
												render: (r) => (
													<span className="font-data text-(--color-foreground-secondary)">{r.trade_date}</span>
												),
											},
											{
												id: "margin_buy_balance",
												header: "融资余额",
												numeric: true,
												sortKey: "margin_buy_balance",
												render: (r) =>
													`融资余额 ${r.margin_buy_balance == null ? "—" : `${(r.margin_buy_balance / 1e8).toFixed(2)} 亿元`}`,
											},
										] satisfies readonly DittoTableColumn<(typeof profile.margin_trading.rows)[number]>[]
									}
									getRowKey={(r) => r.trade_date}
									tbodyClassName="font-data"
									showPresetBar={false}
								/>
							)}
						</BlockShell>
						{profile.pledge_ratio && <PledgeProfile profile={profile.pledge_ratio} />}
					</div>
				)}
			</ContextSection>
		</div>
	);
}
