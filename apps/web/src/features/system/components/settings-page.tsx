import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import {
	type Density,
	type MarketRegion,
	OpsConsoleLayout,
	Panel,
	PanelBody,
	PanelHeader,
	type Theme,
	useUIPreferences,
} from "@/features/shell";
import { useSystemDataHealth } from "../hooks/use-system-data-health";
import { useSystemSettings } from "../hooks/use-system-settings";
import { TokenCornerInspector } from "./token-corner-inspector";

function SegmentedChoice<T extends string>({
	label,
	options,
	value,
	onChange,
	testIdPrefix,
}: {
	readonly label: string;
	readonly options: ReadonlyArray<{ readonly value: T; readonly label: string }>;
	readonly value: T;
	readonly onChange: (next: T) => void;
	readonly testIdPrefix: string;
}) {
	return (
		<div className="flex flex-wrap items-center justify-between gap-2 border-t border-(--color-border-subtle) px-3 py-2.5 first:border-0">
			<span className="text-xs text-(--color-foreground-secondary)">{label}</span>
			<div className="inline-flex overflow-hidden rounded-md border border-(--color-border)">
				{options.map((option) => (
					<button
						key={option.value}
						type="button"
						aria-pressed={value === option.value}
						data-testid={`${testIdPrefix}-${option.value}`}
						onClick={() => onChange(option.value)}
						className={`px-2.5 py-1 text-xs transition-colors ${
							value === option.value
								? "bg-(--interaction-selected-bg) font-medium text-(--color-foreground)"
								: "bg-(--color-surface-1) text-(--color-foreground-secondary) hover:bg-(--color-interaction-hover-subtle-bg)"
						}`}
					>
						{option.label}
					</button>
				))}
			</div>
		</div>
	);
}

const THEME_OPTIONS: ReadonlyArray<{ readonly value: Theme; readonly label: string }> = [
	{ value: "mist", label: "冰川银雾 (Mist)" },
	{ value: "carbon", label: "纯炭 (Carbon)" },
];

const REGION_OPTIONS: ReadonlyArray<{ readonly value: MarketRegion; readonly label: string }> = [
	{ value: "cn", label: "A 股（红涨绿跌）" },
	{ value: "intl", label: "国际（绿涨红跌）" },
];

const DENSITY_OPTIONS: ReadonlyArray<{ readonly value: Density; readonly label: string }> = [
	{ value: "compact", label: "紧凑 (35px)" },
	{ value: "standard", label: "标准 (42px)" },
	{ value: "relaxed", label: "宽松 (50px)" },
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

	const upstreamSources = healthQuery.data?.upstream_sources ?? [];
	const trimmedAccount = defaultHomeAccount.trim();
	const hasExactAccount = availableAccounts.some((acc) => acc.accountId === trimmedAccount);
	const fallbackNotice = computeHomeAccountFallbackNotice(defaultHomeAccount, availableAccounts);

	return (
		<OpsConsoleLayout
			health={
				<div className="flex items-center justify-between gap-2 px-3 py-2 text-xs">
					<span className="font-semibold text-(--color-foreground)">系统设置与工作台偏好</span>
					<span className="text-(--color-foreground-tertiary)">
						本地偏好实时生效 · 上游凭据仅由后端环境变量管理，前端只读状态
					</span>
				</div>
			}
			main={
				<section
					aria-label="系统设置"
					className="grid h-full content-start grid-cols-1 gap-(--section-gap) overflow-y-auto p-(--density-panel-padding) lg:grid-cols-2"
				>
					{/* 1. 工作台偏好 */}
					<Panel data-info-level="l1" data-info-unit="workbench-preferences">
						<PanelHeader title="工作台外观与交互偏好" subtitle="持久化至本地浏览器，即时切换零闪烁" />
						<PanelBody>
							<SegmentedChoice
								label="主题（T 键瞬切）"
								options={THEME_OPTIONS}
								value={theme}
								onChange={setTheme}
								testIdPrefix="settings-theme"
							/>
							<SegmentedChoice
								label="行情涨跌色语义"
								options={REGION_OPTIONS}
								value={marketRegion}
								onChange={setMarketRegion}
								testIdPrefix="settings-region"
							/>
							<SegmentedChoice
								label="表格与工作台密度"
								options={DENSITY_OPTIONS}
								value={density}
								onChange={setDensity}
								testIdPrefix="settings-density"
							/>
							<div className="space-y-1.5 border-t border-(--color-border-subtle) px-3 py-2.5">
								<div className="flex flex-wrap items-center justify-between gap-2">
									<label htmlFor="settings-home-account-select" className="text-xs text-(--color-foreground-secondary)">
										今日驾驶舱默认账户
									</label>
									<select
										id="settings-home-account-select"
										aria-label="今日驾驶舱默认账户"
										data-testid="settings-home-account-select"
										value={trimmedAccount}
										onChange={(e) => setDefaultHomeAccount(e.target.value)}
										className="h-7 min-w-52 rounded-(--radius-xs) border border-(--color-border) bg-(--color-surface-1) px-2 text-xs text-(--color-foreground)"
									>
										<option value="">自动选择（优先首个可用实盘/模拟账户）</option>
										{trimmedAccount && !hasExactAccount && (
											<option value={trimmedAccount}>
												当前保存：{LEGACY_ACCOUNT_LABELS[trimmedAccount] ?? trimmedAccount}（将自动回退）
											</option>
										)}
										{availableAccounts.map((acc) => (
											<option key={acc.accountId} value={acc.accountId}>
												[{acc.kind === "manual" ? "Manual" : "Paper"}] {acc.name}
											</option>
										))}
									</select>
								</div>
								{accountsLoading && (
									<p className="text-xs text-(--color-foreground-tertiary)">正在读取可用实盘与模拟账户列表…</p>
								)}
								{accountsDegraded && (
									<p role="status" className="text-xs text-(--text-warning)">
										部分账户目录读取失败，列表可能不完整。
									</p>
								)}
								{fallbackNotice && (
									<p
										role="status"
										data-testid="settings-home-account-fallback"
										className="rounded-(--radius-xs) border border-(--feedback-banner-warning-border) bg-(--feedback-banner-warning-bg) px-2 py-1 text-xs text-(--color-foreground-secondary)"
									>
										{fallbackNotice}
									</p>
								)}
							</div>
						</PanelBody>
					</Panel>

					{/* 2. 上游数据源只读状态 */}
					<Panel data-testid="settings-upstream-sources">
						<PanelHeader
							title="上游数据源状态（只读）"
							subtitle="Tushare / FRED / 中债登 / fuyao（绝不回传或暴露密钥）"
						/>
						<PanelBody>
							{healthQuery.isLoading ? (
								<div className="p-3">
									<LoadingSkeleton variant="panel" rows={4} />
								</div>
							) : healthQuery.isError ? (
								<div className="p-3 text-xs text-(--color-risk-critical-fg)">
									<p role="alert">
										读取上游源状态失败：{healthQuery.error instanceof Error ? healthQuery.error.message : "未知错误"}
									</p>
									<Button
										type="button"
										size="xs"
										variant="outline"
										className="mt-2"
										onClick={() => void healthQuery.refetch()}
									>
										重试
									</Button>
								</div>
							) : (
								<div className="divide-y divide-(--color-border-subtle)">
									{upstreamSources.map((source) => (
										<div key={source.provider} className="flex items-start justify-between gap-3 px-3 py-2.5 text-xs">
											<div className="min-w-0">
												<div className="flex items-center gap-2">
													<span className="font-data font-semibold text-(--color-foreground)">{source.provider}</span>
													<span className="rounded border border-(--color-border-subtle) bg-(--color-surface-1) px-1.5 py-0.5 font-data text-(--color-foreground-tertiary)">
														{source.role}
													</span>
												</div>
												<p className="mt-0.5 text-(--color-foreground-secondary)">{source.detail}</p>
											</div>
											<div className="flex shrink-0 items-center gap-1.5">
												{source.active && <StatusBadge label="active" variant="healthy" size="sm" />}
												<StatusBadge
													label={source.status}
													variant={
														source.status === "ready" ? "healthy" : source.status === "degraded" ? "warning" : "idle"
													}
													size="sm"
												/>
											</div>
										</div>
									))}
								</div>
							)}
						</PanelBody>
					</Panel>

					{/* 3. 运行时契约身份 */}
					<Panel data-testid="settings-runtime-identity">
						<PanelHeader title="运行时契约身份" subtitle="GET /api/v1/status" />
						<PanelBody>
							{runtime.isLoading ? (
								<div className="p-3">
									<LoadingSkeleton variant="panel" rows={3} />
								</div>
							) : runtime.isError ? (
								<div className="p-3 text-xs text-(--color-risk-critical-fg)">
									<p role="alert">{runtime.error instanceof Error ? runtime.error.message : "运行时状态不可用"}</p>
								</div>
							) : runtime.data ? (
								<dl className="divide-y divide-(--color-border-subtle) text-xs">
									<div className="flex justify-between px-3 py-2">
										<dt className="text-(--color-foreground-tertiary)">Version</dt>
										<dd className="font-data text-(--color-foreground)">{runtime.data.version}</dd>
									</div>
									<div className="flex justify-between px-3 py-2">
										<dt className="text-(--color-foreground-tertiary)">Environment</dt>
										<dd className="font-data text-(--color-foreground)">{runtime.data.environment}</dd>
									</div>
									<div className="flex justify-between px-3 py-2">
										<dt className="text-(--color-foreground-tertiary)">Log level</dt>
										<dd className="font-data text-(--color-foreground)">{runtime.data.observability.level}</dd>
									</div>
								</dl>
							) : null}
						</PanelBody>
					</Panel>

					{/* 4. 开源许可与第三方署名 */}
					<Panel data-testid="settings-attributions">
						<PanelHeader title="开源许可与第三方署名" subtitle="Apache 2.0 署名与仓库根 NOTICE 声明" />
						<PanelBody className="space-y-2 p-3 text-xs text-(--color-foreground-secondary)">
							<p>
								金融 K 线与多副图渲染引擎基于{" "}
								<a
									href="https://www.tradingview.com/"
									target="_blank"
									rel="noreferrer noopener"
									data-testid="settings-tradingview-link"
									className="font-medium text-(--brand-accent) underline underline-offset-2"
								>
									TradingView Lightweight Charts™
								</a>
								（Apache License 2.0）。
							</p>
							<p className="font-data text-(--color-foreground-tertiary)">
								完整版权声明与 NOTICE 文本见仓库根目录 <code>NOTICE</code> 文件。
							</p>
						</PanelBody>
					</Panel>

					{/* 5. V15 活体令牌与去色边角检视台（折叠访问，不新增生产路由） */}
					<TokenCornerInspector />
				</section>
			}
		/>
	);
}
