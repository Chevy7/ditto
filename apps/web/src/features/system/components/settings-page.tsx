import { useRef } from "react";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { WorkspaceSplitLayout } from "@/components/layout";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { SegmentedControl, type SegmentedOption } from "@/components/ui/segmented-control";
import { type Density, type MarketRegion, type Theme, useUIPreferences } from "@/features/shell";
import { describeApiError } from "@/lib/api-error-text";
import { useSystemDataHealth } from "../hooks/use-system-data-health";
import { useSystemSettings } from "../hooks/use-system-settings";
import { useWaveInspection } from "../hooks/use-wave-inspection";
import { formatReadinessDetail, statusLabelZh } from "../lib/system-format";
import { SettingsAlertsSection } from "./settings-alerts-section";
import { SettingsLivePreview } from "./settings-live-preview";
import { WaveInspectionSummary } from "./wave-evidence";

const THEME_OPTIONS: readonly SegmentedOption<Theme>[] = [
	{ value: "mist", label: "银雾", testId: "settings-theme-mist" },
	{ value: "carbon", label: "纯炭", testId: "settings-theme-carbon" },
];

const REGION_OPTIONS: readonly SegmentedOption<MarketRegion>[] = [
	{ value: "cn", label: "A 股（红涨绿跌）", testId: "settings-region-cn" },
	{ value: "intl", label: "国际（绿涨红跌）", testId: "settings-region-intl" },
];

const DENSITY_OPTIONS: readonly SegmentedOption<Density>[] = [
	{ value: "ultra-compact", label: "极密 (28px)", testId: "settings-density-ultra-compact" },
	{ value: "compact", label: "紧凑 (35px)", testId: "settings-density-compact" },
	{ value: "standard", label: "标准 (42px)", testId: "settings-density-standard" },
	{ value: "relaxed", label: "宽松 (50px)", testId: "settings-density-relaxed" },
];

export interface SettingsAccountOption {
	readonly accountId: string;
	readonly name: string;
	readonly kind: "manual" | "paper";
}

export interface SystemSettingsPageProps {
	readonly availableAccounts?: readonly SettingsAccountOption[];
	readonly accountsLoading?: boolean;
	readonly accountsDegraded?: boolean;
}

const LEGACY_ACCOUNT_LABELS: Readonly<Record<string, string>> = {
	model: "模型组合（历史占位）",
	manual: "手工账户（类别占位）",
	paper: "模拟账户（类别占位）",
};

function computeHomeAccountFallbackNotice(
	defaultHomeAccount: string,
	availableAccounts: readonly SettingsAccountOption[],
): string | null {
	const trimmed = defaultHomeAccount.trim();
	if (!trimmed) return null;
	if (availableAccounts.some((acc) => acc.accountId === trimmed)) return null;
	const fallbackTarget = availableAccounts[0]?.name ?? "服务端默认账户";
	if (trimmed === "model") {
		return `模型组合无独立当日持仓损益账本，今日驾驶舱将自动回退展示「${fallbackTarget}」。建议改选具体手工或模拟账户。`;
	}
	if (trimmed === "manual" || trimmed === "paper") {
		const matched = availableAccounts.find((acc) => acc.kind === trimmed);
		const kindLabel = trimmed === "manual" ? "手工账户" : "模拟账户";
		if (matched) {
			return `当前按旧类别「${kindLabel}」自动匹配「${matched.name}」，建议改选具体账户避免歧义。`;
		}
		if (availableAccounts.length > 0) {
			return `偏好类别「${kindLabel}」下暂无账户，将自动回退展示「${fallbackTarget}」。`;
		}
		return null;
	}
	if (availableAccounts.length > 0) {
		return `已保存的账户「${trimmed}」未在当前账户列表中找到，将自动回退展示「${fallbackTarget}」。`;
	}
	return null;
}

export function SystemSettingsPage({
	availableAccounts = [],
	accountsLoading = false,
	accountsDegraded = false,
}: SystemSettingsPageProps = {}) {
	const {
		theme,
		setTheme,
		density,
		setDensity,
		marketRegion,
		setMarketRegion,
		defaultHomeAccount,
		setDefaultHomeAccount,
	} = useUIPreferences();
	const healthQuery = useSystemDataHealth();
	const { runtime } = useSystemSettings();

	const health = healthQuery.isError || healthQuery.isPaused ? undefined : healthQuery.data;
	const { context, evidence } = useWaveInspection(health);
	const upstreamSources = health?.upstream_sources ?? [];
	const connections = useRef<HTMLElement>(null);
	const faults = upstreamSources.filter((s) => s.status !== "ready" && s.status !== "standby");
	const trimmedAccount = defaultHomeAccount.trim();
	const hasExactAccount = availableAccounts.some((acc) => acc.accountId === trimmedAccount);
	const fallbackNotice = computeHomeAccountFallbackNotice(defaultHomeAccount, availableAccounts);

	const header = (
		<div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-sm">
			<h1 className="ditto-page-title font-semibold text-(--text-primary)">偏好设置</h1>
			{context && <p className="font-medium text-(--text-secondary)">{context} · 连接状态单独核对</p>}
			<Button
				type="button"
				variant="outline"
				size="sm"
				onClick={() => {
					const target = connections.current;
					(target?.querySelector<HTMLElement>("[data-source-fault]") ?? target)?.focus();
				}}
			>
				{healthQuery.isError ? "定位连接读取失败" : faults.length ? `定位 ${faults.length} 项连接异常` : "定位数据连接"}
			</Button>
		</div>
	);

	return (
		<WorkspaceSplitLayout
			header={header}
			splitColumns="50fr 50fr"
			left={
				<div
					data-reading-container="settings"
					className="flex min-w-0 max-w-6xl flex-col divide-y divide-(--border-subtle) text-sm"
				>
					{evidence && (
						<div className="px-4">
							<WaveInspectionSummary
								evidence={evidence}
								refreshing={healthQuery.isFetching}
								onRefresh={() => void healthQuery.refetch()}
							/>
						</div>
					)}
					{health?.use_readiness && health.use_readiness.length > 0 && (
						<div
							data-testid="settings-use-readiness-summary"
							className="flex flex-wrap gap-x-4 gap-y-1 bg-(--surface-canvas) px-4 py-2 text-xs text-(--text-secondary)"
						>
							{health.use_readiness.map((item) => (
								<span key={item.use_key} className="min-w-0 max-w-full wrap-anywhere">
									<strong className="font-medium text-(--text-primary)">{item.label}</strong>{" "}
									<span
										className={item.status === "lagging" || item.status === "blocked" ? "text-(--status-warn-fg)" : ""}
									>
										{statusLabelZh(item.status)}
									</span>{" "}
									· {formatReadinessDetail(health.current_clock, item)}
								</span>
							))}
						</div>
					)}
					{/* 1. Appearance, Color Polarity, Density, Home Account */}
					<section
						aria-label="外观与交互偏好"
						data-info-level="l1"
						data-info-unit="workbench-preferences"
						className="divide-y divide-(--border-subtle)"
					>
						<div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5">
							<div>
								<div className="font-medium text-(--text-primary)">外观主题（T 键瞬切）</div>
								<div className="text-(--text-tertiary)">双极冰川银雾与纯炭深色，零闪烁切换</div>
							</div>
							<SegmentedControl
								ariaLabel="主题选择"
								size="xs"
								options={THEME_OPTIONS}
								value={theme}
								onValueChange={setTheme}
							/>
						</div>

						<div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5">
							<div>
								<div className="font-medium text-(--text-primary)">行情涨跌色语义</div>
								<div className="text-(--text-tertiary)">全站数字、K 线与热力图同步切换</div>
							</div>
							<SegmentedControl
								ariaLabel="涨跌色语义"
								size="xs"
								options={REGION_OPTIONS}
								value={marketRegion}
								onValueChange={setMarketRegion}
							/>
						</div>

						<div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5">
							<div>
								<div className="font-medium text-(--text-primary)">表格与工作台密度</div>
								<div className="text-(--text-tertiary)">四档固定行高，刷新首帧零跳变</div>
							</div>
							<SegmentedControl
								ariaLabel="表格密度"
								size="xs"
								options={DENSITY_OPTIONS}
								value={density}
								onValueChange={setDensity}
							/>
						</div>

						<div className="space-y-1.5 px-4 py-2.5">
							<div className="flex flex-wrap items-center justify-between gap-2">
								<label htmlFor="settings-home-account-select" className="font-medium text-(--text-primary)">
									今日驾驶舱默认账户
								</label>
								<select
									id="settings-home-account-select"
									aria-label="今日驾驶舱默认账户"
									data-testid="settings-home-account-select"
									value={trimmedAccount}
									onChange={(e) => setDefaultHomeAccount(e.target.value)}
									className="h-7 min-w-52 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-2 text-sm text-(--text-primary)"
								>
									<option value="">自动选择（优先首个可用实盘/模拟账户）</option>
									{trimmedAccount && !hasExactAccount && (
										<option value={trimmedAccount}>
											当前保存：{LEGACY_ACCOUNT_LABELS[trimmedAccount] ?? trimmedAccount}（将自动回退）
										</option>
									)}
									{availableAccounts.map((acc) => (
										<option key={acc.accountId} value={acc.accountId}>
											[{acc.kind === "manual" ? "实盘" : "模拟"}] {acc.name}
										</option>
									))}
								</select>
							</div>
							{accountsLoading && <p className="text-(--text-tertiary)">正在读取可用实盘与模拟账户列表…</p>}
							{accountsDegraded && (
								<p role="status" className="text-(--status-warn-fg)">
									部分账户目录读取失败，列表可能不完整。
								</p>
							)}
							{fallbackNotice && (
								<p
									role="status"
									data-testid="settings-home-account-fallback"
									className="border-l-2 border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) px-2.5 py-1 text-(--text-secondary)"
								>
									{fallbackNotice}
								</p>
							)}
						</div>
					</section>

					{/* 2. Collapsible Alert Rules Matrix */}
					<SettingsAlertsSection />

					{/* 3. Upstream Data Sources (Readonly) */}
					<section
						ref={connections}
						tabIndex={-1}
						aria-label="数据连接"
						data-testid="settings-upstream-sources"
						className="px-4 py-3 focus:outline-2 focus:-outline-offset-2 focus:outline-(--border-focus)"
					>
						<div className="mb-2 flex items-center justify-between gap-2">
							<h2 className="font-semibold text-(--text-primary)">数据连接</h2>
							<span className="text-(--text-tertiary)">只读 · 凭据在后端管理</span>
							<Button type="button" size="xs" variant="outline" onClick={() => void healthQuery.refetch()}>
								只读刷新
							</Button>
						</div>
						{healthQuery.isPaused ? (
							<p role="status">连接暂停，数据源状态待核。</p>
						) : healthQuery.isLoading ? (
							<LoadingSkeleton variant="panel" rows={3} />
						) : healthQuery.isError ? (
							<div className="space-y-1.5 text-(--status-danger-fg)">
								<p role="alert">读取上游源状态失败：{describeApiError(healthQuery.error, "请稍后重试")}</p>
								<Button type="button" size="xs" variant="outline" onClick={() => void healthQuery.refetch()}>
									重试
								</Button>
							</div>
						) : (
							<div className="divide-y divide-(--border-subtle) border-t border-(--border-subtle)">
								{upstreamSources.map((source) => {
									const isFredUnconfigured =
										source.provider.toLowerCase().includes("fred") &&
										source.status !== "ready" &&
										source.status !== "degraded" &&
										source.status !== "standby";
									const showActiveBadge = source.active && (source.status === "ready" || source.status === "degraded");
									const detailText = isFredUnconfigured
										? source.detail.includes("FRED API key not configured")
											? "FRED 密钥未配置（仅影响海外宏观与美债 macro_us_indicator_vintages，不影响 A 股与 ETF）"
											: !source.detail.includes("macro_us_indicator_vintages")
												? `${source.detail}${source.detail ? " · " : ""}仅影响海外宏观与美债 macro_us_indicator_vintages`
												: source.detail
										: source.detail;
									return (
										<div
											key={source.provider}
											tabIndex={-1}
											data-source-fault={faults.includes(source) || undefined}
											data-testid={`settings-source-${source.provider}`}
											className="flex items-center justify-between gap-2 py-1.5 focus:outline-2 focus:-outline-offset-2 focus:outline-(--border-focus)"
										>
											<div className="min-w-0">
												<span className="font-data font-semibold text-(--text-primary)">{source.provider}</span>
												<span className="ml-2 font-data text-(--text-tertiary)">
													{{ primary: "主源", secondary: "辅助源", emergency_fallback: "应急备源" }[source.role]}
												</span>
												<span className="ml-2 text-(--text-secondary)">{detailText}</span>
											</div>
											<div className="flex shrink-0 items-center gap-1">
												{showActiveBadge && <StatusBadge label="活跃" variant="healthy" size="sm" />}
												<StatusBadge
													label={
														source.status === "ready"
															? "就绪"
															: source.status === "degraded"
																? "降级"
																: source.status === "standby"
																	? "备源待命"
																	: "未配置"
													}
													variant={
														source.status === "ready" ? "healthy" : source.status === "degraded" ? "warning" : "idle"
													}
													size="sm"
												/>
											</div>
										</div>
									);
								})}
							</div>
						)}
					</section>

					{/* 4. Runtime Identity & Open-Source Attribution */}
					<section aria-label="运行时与开源声明" className="grid grid-cols-1 gap-3 px-4 py-3 sm:grid-cols-2">
						<div data-testid="settings-runtime-identity">
							<h2 className="font-semibold text-(--text-primary)">运行时契约身份</h2>
							{runtime.isLoading ? (
								<LoadingSkeleton variant="panel" rows={2} />
							) : runtime.isError ? (
								<p role="alert" className="mt-1 text-(--status-danger-fg)">
									{describeApiError(runtime.error, "运行时状态不可用")}
								</p>
							) : runtime.data ? (
								<dl className="mt-1 space-y-0.5 font-data text-(--text-secondary)">
									<div className="flex justify-between">
										<dt className="text-(--text-tertiary)">版本</dt>
										<dd className="text-(--text-primary)">{runtime.data.version}</dd>
									</div>
									<div className="flex justify-between">
										<dt className="text-(--text-tertiary)">环境</dt>
										<dd className="text-(--text-primary)">{runtime.data.environment}</dd>
									</div>
									<div className="flex justify-between">
										<dt className="text-(--text-tertiary)">日志级别</dt>
										<dd className="text-(--text-primary)">{runtime.data.observability.level}</dd>
									</div>
								</dl>
							) : null}
						</div>

						<div data-testid="settings-attributions" className="space-y-1 text-(--text-secondary)">
							<h2 className="font-semibold text-(--text-primary)">开源许可与署名</h2>
							<p>
								K 线渲染基于{" "}
								<a
									href="https://www.tradingview.com/"
									target="_blank"
									rel="noreferrer noopener"
									data-testid="settings-tradingview-link"
									className="font-medium text-(--brand-accent) underline underline-offset-2"
								>
									TradingView Lightweight Charts™
								</a>
								（Apache 2.0）。
							</p>
							<p className="font-data text-(--text-tertiary)">完整版权声明见仓库根 NOTICE 文件。</p>
						</div>
					</section>
				</div>
			}
			right={<SettingsLivePreview theme={theme} density={density} marketRegion={marketRegion} />}
		/>
	);
}
