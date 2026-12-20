import { useState } from "react";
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
import type { AlertRulePreference, TestAlertReceipt, TestAlertRequest } from "../api/system-v2";
import {
	useAlertPreferences,
	useSendTestAlertMutation,
	useSystemDataHealth,
	useUpdateAlertPreferencesMutation,
} from "../hooks/use-system-data-health";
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
	{ value: "ultra-compact", label: "极密 (28px)" },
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
	const alertsQuery = useAlertPreferences();
	const updateAlertsMutation = useUpdateAlertPreferencesMutation();
	const sendTestAlertMutation = useSendTestAlertMutation();
	const { runtime } = useSystemSettings();
	const [testChannel, setTestChannel] = useState<TestAlertRequest["channel"]>("both");
	const [testReceipt, setTestReceipt] = useState<TestAlertReceipt | null>(null);
	const [alertFeedback, setAlertFeedback] = useState<string | null>(null);
	const [devDiagnosticsOpen, setDevDiagnosticsOpen] = useState(false);

	const upstreamSources = healthQuery.data?.upstream_sources ?? [];
	const trimmedAccount = defaultHomeAccount.trim();
	const hasExactAccount = availableAccounts.some((acc) => acc.accountId === trimmedAccount);
	const fallbackNotice = computeHomeAccountFallbackNotice(defaultHomeAccount, availableAccounts);

	const densityMeta =
		density === "ultra-compact"
			? { label: "极密 (28px)", rowPad: "py-0.5", visibleRows: 8 }
			: density === "compact"
				? { label: "紧凑 (35px)", rowPad: "py-1", visibleRows: 6 }
				: density === "relaxed"
					? { label: "宽松 (50px)", rowPad: "py-2.5", visibleRows: 4 }
					: { label: "标准 (42px)", rowPad: "py-1.5", visibleRows: 5 };

	const handleToggleAlertRule = (rule: AlertRulePreference, field: "enabled" | "macos_enabled" | "email_enabled") => {
		setAlertFeedback(null);
		updateAlertsMutation.mutate(
			{
				rules: [
					{
						rule_key: rule.rule_key,
						enabled: field === "enabled" ? !rule.enabled : rule.enabled,
						macos_enabled: field === "macos_enabled" ? !rule.macos_enabled : rule.macos_enabled,
						email_enabled: field === "email_enabled" ? !rule.email_enabled : rule.email_enabled,
						cooldown_minutes: rule.cooldown_minutes,
					},
				],
			},
			{
				onSuccess: () => setAlertFeedback(`已更新规则「${rule.label}」通知开关。`),
				onError: (err) => setAlertFeedback(`更新告警规则失败：${err instanceof Error ? err.message : "未知错误"}`),
			},
		);
	};

	const handleSendTestAlert = () => {
		setAlertFeedback(null);
		sendTestAlertMutation.mutate(
			{ channel: testChannel },
			{
				onSuccess: (receipt) => setTestReceipt(receipt),
				onError: (err) => setAlertFeedback(`发送测试通知失败：${err instanceof Error ? err.message : "未知错误"}`),
			},
		);
	};

	return (
		<OpsConsoleLayout
			health={
				<div className="flex items-center justify-between gap-2 px-3 py-2 text-xs">
					<h1 className="font-semibold text-(--color-foreground)">系统设置与工作台偏好</h1>
					<span className="text-(--color-foreground-tertiary)">
						本地偏好实时生效 · 上游凭据仅由后端环境变量管理，前端只读状态
					</span>
				</div>
			}
			main={
				<section aria-label="系统设置" className="h-full overflow-y-auto p-(--density-panel-padding)">
					<div
						data-reading-container="settings"
						className="mx-auto grid w-full max-w-6xl grid-cols-1 items-start gap-(--section-gap) lg:grid-cols-2"
					>
						{/* 1. 工作台偏好 */}
						<Panel data-info-level="l1" data-info-unit="workbench-preferences" className="lg:col-span-2">
							<PanelHeader title="工作台外观与交互偏好" subtitle="持久化至本地浏览器，即时切换零闪烁" />
							<PanelBody scrollable={false}>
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
										<label
											htmlFor="settings-home-account-select"
											className="text-xs text-(--color-foreground-secondary)"
										>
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

						{/* 2. 分级告警通道与规则路由（macOS 原生通知 + SMTP 邮件 + 发送测试通知） */}
						<Panel data-testid="settings-alerts-panel" className="lg:col-span-2">
							<PanelHeader
								title="macOS 原生通知与邮件分级告警"
								subtitle="按 P0 / P1 规则逐项开关通道，支持冷却防风暴去重与实时测试回执"
								actions={
									<div className="flex flex-wrap items-center gap-1.5">
										{alertsQuery.data && (
											<>
												<StatusBadge
													label={alertsQuery.data.channels.macos_available ? "macOS 可用" : "macOS 不可用"}
													variant={alertsQuery.data.channels.macos_available ? "healthy" : "warning"}
													size="sm"
												/>
												<StatusBadge
													label={alertsQuery.data.channels.email_configured ? "SMTP 已配置" : "SMTP 未配置"}
													variant={alertsQuery.data.channels.email_configured ? "healthy" : "idle"}
													size="sm"
												/>
											</>
										)}
										<select
											aria-label="测试通知通道"
											value={testChannel}
											onChange={(e) => setTestChannel(e.currentTarget.value as TestAlertRequest["channel"])}
											className="h-7 rounded-(--radius-xs) border border-(--border-subtle) bg-(--surface-panel-base) px-2 text-xs text-(--text-primary)"
										>
											<option value="both">全部通道 (macOS + 邮件)</option>
											<option value="macos">仅 macOS 原生通知</option>
											<option value="email">仅 SMTP 邮件</option>
										</select>
										<Button
											type="button"
											size="xs"
											variant="default"
											data-testid="settings-send-test-alert"
											disabled={sendTestAlertMutation.isPending}
											onClick={handleSendTestAlert}
										>
											{sendTestAlertMutation.isPending ? "发送中…" : "发送测试通知"}
										</Button>
									</div>
								}
							/>
							<PanelBody scrollable={false} className="space-y-2.5 p-3 text-xs">
								{alertFeedback && (
									<p
										role="status"
										className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-3 py-1.5 text-(--text-secondary)"
									>
										{alertFeedback}
									</p>
								)}
								{testReceipt && (
									<div
										role="status"
										data-testid="settings-test-alert-receipt"
										className="rounded-(--radius-3) border border-(--border-strong) bg-(--surface-canvas) p-2.5 space-y-1.5"
									>
										<div className="flex flex-wrap items-center justify-between gap-2">
											<span className="font-medium text-(--text-primary)">
												测试通知发送回执（请求通道：{testReceipt.requested_channel}）
											</span>
											<span className="font-data text-(--text-tertiary)">{testReceipt.sent_at}</span>
										</div>
										<div className="flex flex-wrap gap-2">
											{testReceipt.results.map((item) => (
												<span
													key={item.channel}
													className={`rounded-(--radius-2) border px-2 py-0.5 font-data ${
														item.ok
															? "border-(--border-subtle) bg-(--status-ok-bg) text-(--status-ok-fg)"
															: "border-(--feedback-banner-warning-border) bg-(--status-warn-bg) text-(--status-warn-fg)"
													}`}
												>
													{item.channel}: {item.status}
													{item.reason ? ` (${item.reason})` : ""}
												</span>
											))}
										</div>
									</div>
								)}
								{alertsQuery.isLoading ? (
									<LoadingSkeleton variant="table" rows={3} />
								) : alertsQuery.isError ? (
									<p role="alert" className="text-(--status-danger-fg)">
										无法读取告警偏好：{alertsQuery.error instanceof Error ? alertsQuery.error.message : "未知错误"}
									</p>
								) : (
									<div className="overflow-x-auto rounded-(--radius-3) border border-(--border-subtle)">
										<table className="w-full border-collapse text-xs">
											<thead>
												<tr className="border-b border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)">
													<th className="px-2.5 py-1.5 text-left font-medium">级别</th>
													<th className="px-2.5 py-1.5 text-left font-medium">规则与说明</th>
													<th className="px-2 py-1.5 text-left font-medium">防风暴策略</th>
													<th className="px-2 py-1.5 text-center font-medium">总开关</th>
													<th className="px-2 py-1.5 text-center font-medium">macOS</th>
													<th className="px-2 py-1.5 text-center font-medium">邮件</th>
												</tr>
											</thead>
											<tbody className="divide-y divide-(--border-subtle)">
												{(alertsQuery.data?.rules ?? []).map((rule) => (
													<tr key={rule.rule_key} className="hover:bg-(--interaction-hover-subtle-bg)">
														<td className="px-2.5 py-2">
															<span
																className={`rounded-(--radius-2) px-1.5 py-0.5 font-data font-semibold ${
																	rule.tier === "P0"
																		? "bg-(--status-danger-bg) text-(--status-danger-fg)"
																		: "bg-(--status-warn-bg) text-(--status-warn-fg)"
																}`}
															>
																{rule.tier}
															</span>
														</td>
														<td className="px-2.5 py-2">
															<div className="font-medium text-(--text-primary)">{rule.label}</div>
															<div className="text-(--text-tertiary)">{rule.description}</div>
														</td>
														<td className="px-2 py-2 font-data text-(--text-secondary)">
															{rule.dedup_mode === "once_per_day" ? "每日一次" : `冷却 ${rule.cooldown_minutes} 分钟`}
														</td>
														<td className="px-2 py-2 text-center">
															<button
																type="button"
																aria-pressed={rule.enabled}
																data-testid={`alert-rule-enabled-${rule.rule_key}`}
																disabled={updateAlertsMutation.isPending}
																onClick={() => handleToggleAlertRule(rule, "enabled")}
																className={`rounded-(--radius-2) border px-2 py-0.5 font-medium ${
																	rule.enabled
																		? "border-(--border-subtle) bg-(--status-ok-bg) text-(--status-ok-fg)"
																		: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)"
																}`}
															>
																{rule.enabled ? "已开启" : "已关闭"}
															</button>
														</td>
														<td className="px-2 py-2 text-center">
															<button
																type="button"
																aria-pressed={rule.macos_enabled}
																data-testid={`alert-rule-macos-${rule.rule_key}`}
																disabled={updateAlertsMutation.isPending || !rule.enabled}
																onClick={() => handleToggleAlertRule(rule, "macos_enabled")}
																className={`rounded-(--radius-2) border px-2 py-0.5 ${
																	rule.macos_enabled && rule.enabled
																		? "border-(--border-strong) bg-(--interaction-selected-bg) text-(--text-primary)"
																		: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)"
																}`}
															>
																{rule.macos_enabled ? "推送" : "关"}
															</button>
														</td>
														<td className="px-2 py-2 text-center">
															<button
																type="button"
																aria-pressed={rule.email_enabled}
																data-testid={`alert-rule-email-${rule.rule_key}`}
																disabled={updateAlertsMutation.isPending || !rule.enabled}
																onClick={() => handleToggleAlertRule(rule, "email_enabled")}
																className={`rounded-(--radius-2) border px-2 py-0.5 ${
																	rule.email_enabled && rule.enabled
																		? "border-(--border-strong) bg-(--interaction-selected-bg) text-(--text-primary)"
																		: "border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)"
																}`}
															>
																{rule.email_enabled ? "发送" : "关"}
															</button>
														</td>
													</tr>
												))}
											</tbody>
										</table>
									</div>
								)}
							</PanelBody>
						</Panel>

						{/* 3. 上游数据源只读状态 */}
						<Panel data-testid="settings-upstream-sources">
							<PanelHeader
								title="上游数据源状态（只读）"
								subtitle="Tushare / FRED / 中债登 / fuyao（绝不回传或暴露密钥）"
							/>
							<PanelBody scrollable={false}>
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
							<PanelHeader title="运行时契约身份" subtitle="GET /api/v1/system/status" />
							<PanelBody scrollable={false}>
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
							<PanelBody scrollable={false} className="space-y-2 p-3 text-xs text-(--color-foreground-secondary)">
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

						{/* 5. 开发者视觉诊断与令牌检视台（默认收敛折叠，不向普通实盘界面暴露样例数据） */}
						<Panel data-testid="settings-dev-diagnostics" className="lg:col-span-2">
							<PanelHeader
								title="开发者视觉诊断与令牌检视"
								subtitle="仅用于视觉回归与色阶/边角自检；常规交易无需展开"
								actions={
									<Button
										type="button"
										size="xs"
										variant="outline"
										aria-expanded={devDiagnosticsOpen}
										data-testid="settings-dev-diagnostics-toggle"
										onClick={() => setDevDiagnosticsOpen((prev) => !prev)}
									>
										{devDiagnosticsOpen ? "收起诊断工具" : "展开视觉诊断与令牌检视"}
									</Button>
								}
							/>
							{devDiagnosticsOpen && (
								<PanelBody scrollable={false} className="space-y-4 p-3">
									<div
										data-testid="settings-live-corner-preview"
										className="space-y-2.5 rounded-(--radius-3) border border-(--border-subtle) p-3 text-xs"
									>
										<div className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-2">
											<span className="font-semibold text-(--text-primary)">V15 活体边角实时预览</span>
											<span className="font-data text-(--text-tertiary)">
												{theme === "mist" ? "冰川银雾 (Mist)" : "纯炭 (Carbon)"} ·{" "}
												{marketRegion === "cn" ? "A 股红涨" : "国际绿涨"} · {densityMeta.label}（220px 可见{" "}
												{densityMeta.visibleRows} 行）
											</span>
										</div>
										<div className="flex flex-wrap items-baseline justify-between gap-2 rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) px-3 py-2 font-data tabular-nums">
											<div>
												<span className="text-(--text-tertiary)">当日浮盈</span>
												<span className="ml-2 text-base font-semibold text-(--market-up-fg)">
													+<span className="num-currency">¥</span>12,480
													<span className="num-decimal">.50</span>
												</span>
											</div>
											<div>
												<span className="text-(--text-tertiary)">回撤样例</span>
												<span className="ml-2 text-base font-semibold text-(--market-down-fg)">
													−<span className="num-currency">¥</span>3,215
													<span className="num-decimal">.20</span>
												</span>
											</div>
										</div>
										<div className="overflow-x-auto rounded-(--radius-3) border border-(--border-subtle)">
											<table className="w-full border-collapse text-xs">
												<thead>
													<tr className="border-b border-(--border-subtle) bg-(--surface-canvas) text-(--text-tertiary)">
														<th className="px-2.5 py-1.5 text-left font-medium">边角样例标的</th>
														<th className="px-2 py-1.5 text-right font-medium">报价 / 涨跌</th>
														<th className="px-2.5 py-1.5 text-right font-medium">约束说明</th>
													</tr>
												</thead>
												<tbody className="divide-y divide-(--border-subtle)">
													<tr data-row-selected="true">
														<td className={`max-w-52 px-2.5 ${densityMeta.rowPad}`}>
															<div className="break-words font-medium text-(--text-primary)">
																国泰中证全指证券公司交易型开放式指数证券投资基金 ETF
															</div>
															<div className="font-data text-(--text-muted-on-selected)">
																512880.SH · 长 ETF 名称折行
															</div>
														</td>
														<td className={`px-2 ${densityMeta.rowPad} text-right font-data tabular-nums`}>
															<span className="text-(--text-primary)">1.184</span>{" "}
															<span className="text-(--market-up-sel-fg)">+2.15%</span>
														</td>
														<td className={`px-2.5 ${densityMeta.rowPad} text-right font-data text-(--brand-accent)`}>
															选中保对比
														</td>
													</tr>
													<tr>
														<td className={`px-2.5 ${densityMeta.rowPad}`}>
															<div className="font-medium text-(--text-primary)">韦尔股份</div>
															<div className="font-data text-(--text-tertiary)">603501.SH · 近零资金缺口</div>
														</td>
														<td className={`px-2 ${densityMeta.rowPad} text-right font-data tabular-nums`}>
															<span className="text-(--text-primary)">96.45</span>{" "}
															<span className="text-(--market-down-fg)">−0.74%</span>
														</td>
														<td className={`px-2.5 ${densityMeta.rowPad} text-right font-data text-(--status-warn-fg)`}>
															缺口 ¥2,310
														</td>
													</tr>
													<tr>
														<td className={`px-2.5 ${densityMeta.rowPad}`}>
															<div className="font-medium text-(--text-primary)">寒武纪</div>
															<div className="font-data text-(--text-tertiary)">688256.SH · 科创固定手数</div>
														</td>
														<td className={`px-2 ${densityMeta.rowPad} text-right font-data tabular-nums`}>
															<span className="text-(--text-primary)">324.80</span>{" "}
															<span className="text-(--market-up-fg)">+1.40%</span>
														</td>
														<td className={`px-2.5 ${densityMeta.rowPad} text-right font-data text-(--text-secondary)`}>
															200 股起步
														</td>
													</tr>
													<tr>
														<td className={`px-2.5 ${densityMeta.rowPad}`}>
															<div className="font-medium text-(--text-primary)">海光信息</div>
															<div className="font-data text-(--text-tertiary)">688041.SH · 停牌样例</div>
														</td>
														<td className={`px-2 ${densityMeta.rowPad} text-right font-data text-(--status-warn-fg)`}>
															停牌 · 无报价
														</td>
														<td className={`px-2.5 ${densityMeta.rowPad} text-right font-data text-(--text-tertiary)`}>
															昨收 132.40
														</td>
													</tr>
												</tbody>
											</table>
										</div>
									</div>
									<TokenCornerInspector />
								</PanelBody>
							)}
						</Panel>
					</div>
				</section>
			}
		/>
	);
}
