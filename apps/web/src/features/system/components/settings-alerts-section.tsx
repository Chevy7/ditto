import { useState } from "react";
import { LoadingSkeleton } from "@/components/data/skeleton/loading-skeleton";
import { StatusBadge } from "@/components/status";
import { Button } from "@/components/ui/button";
import { DittoCheckbox } from "@/components/ui/ditto-checkbox";
import { describeApiError } from "@/lib/api-error-text";
import type { AlertRulePreference, TestAlertReceipt, TestAlertRequest } from "../api/system";
import {
	useAlertPreferences,
	useSendTestAlertMutation,
	useUpdateAlertPreferencesMutation,
} from "../hooks/use-system-data-health";

export function SettingsAlertsSection() {
	const alertsQuery = useAlertPreferences();
	const updateAlertsMutation = useUpdateAlertPreferencesMutation();
	const sendTestAlertMutation = useSendTestAlertMutation();

	const [expanded, setExpanded] = useState(false);
	const [testChannel, setTestChannel] = useState<TestAlertRequest["channel"]>("both");
	const [testReceipt, setTestReceipt] = useState<TestAlertReceipt | null>(null);
	const [alertFeedback, setAlertFeedback] = useState<string | null>(null);

	const rules = alertsQuery.data?.rules ?? [];
	const enabledCount = rules.filter((r) => r.enabled).length;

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
				onError: (err) => setAlertFeedback(`更新告警规则失败：${describeApiError(err, "请稍后重试")}`),
			},
		);
	};

	const handleSendTestAlert = () => {
		setAlertFeedback(null);
		sendTestAlertMutation.mutate(
			{ channel: testChannel },
			{
				onSuccess: (receipt) => setTestReceipt(receipt),
				onError: (err) => setAlertFeedback(`发送测试通知失败：${describeApiError(err, "请稍后重试")}`),
			},
		);
	};

	return (
		<section
			aria-label="分级告警通道与规则路由"
			data-testid="settings-alerts-panel"
			className="space-y-2.5 px-4 py-3 text-xs"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div>
					<h2 className="font-semibold text-(--text-primary)">macOS 原生通知与邮件分级告警</h2>
					<p className="text-(--text-tertiary)">
						按 P0 / P1 规则管理通知与冷却去重{rules.length > 0 ? `（已启用 ${enabledCount}/${rules.length} 条）` : ""}
					</p>
				</div>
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
					<Button
						type="button"
						size="xs"
						variant="outline"
						aria-expanded={expanded}
						data-testid="settings-alerts-toggle"
						onClick={() => setExpanded((prev) => !prev)}
					>
						{expanded ? "收起规则矩阵" : `展开规则矩阵 (${rules.length})`}
					</Button>
				</div>
			</div>

			<div className="flex flex-wrap items-center gap-2">
				<select
					aria-label="测试通知通道"
					value={testChannel}
					onChange={(e) => setTestChannel(e.currentTarget.value as TestAlertRequest["channel"])}
					className="h-7 rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-panel-base) px-2 text-xs text-(--text-primary)"
				>
					<option value="both">全部通道 (macOS + 邮件)</option>
					<option value="macos">仅 macOS 原生通知</option>
					<option value="email">仅 SMTP 邮件</option>
				</select>
				<Button
					type="button"
					size="xs"
					variant="outline"
					data-testid="settings-send-test-alert"
					disabled={sendTestAlertMutation.isPending}
					onClick={handleSendTestAlert}
				>
					{sendTestAlertMutation.isPending ? "发送中…" : "发送测试通知"}
				</Button>
			</div>

			{alertFeedback && (
				<p role="status" className="border-l-2 border-(--brand-accent) pl-2.5 text-(--text-secondary)">
					{alertFeedback}
				</p>
			)}

			{testReceipt && (
				<div
					role="status"
					data-testid="settings-test-alert-receipt"
					className="space-y-1 border-l-2 border-(--border-strong) bg-(--surface-canvas) px-3 py-2"
				>
					<div className="flex flex-wrap items-center justify-between gap-2">
						<span className="font-medium text-(--text-primary)">
							测试通知回执（通道：{testReceipt.requested_channel}）
						</span>
						<span className="font-data text-(--text-tertiary)">{testReceipt.sent_at}</span>
					</div>
					<div className="flex flex-wrap gap-2 font-data">
						{testReceipt.results.map((item) => (
							<span key={item.channel} className={item.ok ? "text-(--status-ok-fg)" : "text-(--status-warn-fg)"}>
								{item.channel}: {item.status}
								{item.reason ? ` (${item.reason})` : ""}
							</span>
						))}
					</div>
				</div>
			)}

			{expanded && (
				<div>
					{alertsQuery.isLoading ? (
						<LoadingSkeleton variant="table" rows={3} />
					) : alertsQuery.isError ? (
						<p role="alert" className="text-(--status-danger-fg)">
							无法读取告警偏好：{describeApiError(alertsQuery.error, "请稍后重试")}
						</p>
					) : (
						<div className="overflow-x-auto border-t border-(--border-subtle)">
							<table className="w-full border-collapse text-xs">
								<thead>
									<tr className="border-b border-(--border-subtle) text-(--text-tertiary)">
										<th className="py-1.5 pr-2 text-left font-medium">级别</th>
										<th className="px-2 py-1.5 text-left font-medium">规则</th>
										<th className="px-2 py-1.5 text-left font-medium">去重</th>
										<th className="px-2 py-1.5 text-center font-medium">启用</th>
										<th className="px-2 py-1.5 text-center font-medium">macOS</th>
										<th className="py-1.5 pl-2 text-center font-medium">邮件</th>
									</tr>
								</thead>
								<tbody className="divide-y divide-(--border-subtle)">
									{rules.map((rule) => (
										<tr key={rule.rule_key} className="hover:bg-(--interaction-hover-subtle-bg)">
											<td className="py-2 pr-2">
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
											<td className="px-2 py-2">
												<div className="font-medium text-(--text-primary)">{rule.label}</div>
												<div className="text-(--text-tertiary)">{rule.description}</div>
											</td>
											<td className="px-2 py-2 font-data text-(--text-secondary)">
												{rule.dedup_mode === "once_per_day" ? "每日一次" : `${rule.cooldown_minutes}m`}
											</td>
											<td className="px-2 py-2 text-center">
												<DittoCheckbox
													ariaLabel={`${rule.label}总开关`}
													testId={`alert-rule-enabled-${rule.rule_key}`}
													checked={rule.enabled}
													disabled={updateAlertsMutation.isPending}
													onCheckedChange={() => handleToggleAlertRule(rule, "enabled")}
												/>
											</td>
											<td className="px-2 py-2 text-center">
												<DittoCheckbox
													ariaLabel={`${rule.label} macOS 推送`}
													testId={`alert-rule-macos-${rule.rule_key}`}
													checked={rule.macos_enabled}
													disabled={updateAlertsMutation.isPending || !rule.enabled}
													onCheckedChange={() => handleToggleAlertRule(rule, "macos_enabled")}
												/>
											</td>
											<td className="py-2 pl-2 text-center">
												<DittoCheckbox
													ariaLabel={`${rule.label}邮件推送`}
													testId={`alert-rule-email-${rule.rule_key}`}
													checked={rule.email_enabled}
													disabled={updateAlertsMutation.isPending || !rule.enabled}
													onCheckedChange={() => handleToggleAlertRule(rule, "email_enabled")}
												/>
											</td>
										</tr>
									))}
								</tbody>
							</table>
						</div>
					)}
				</div>
			)}
		</section>
	);
}
