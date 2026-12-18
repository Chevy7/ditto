import { Link } from "@tanstack/react-router";
import { readDataHealthOutlook, useSystemDataHealth } from "@/features/system";

/**
 * "N 条警示" capsule of the V15 top bar: every data-readiness use the system reports as
 * anything but ready, linking to /system where each of them is handled. It stays silent
 * while the system is healthy.
 *
 * shortcut: data-health anomalies only, until a light risk/DQ aggregate endpoint exists.
 */
export function SystemAlertCapsule() {
	const health = useSystemDataHealth();
	const outlook = health.data ? readDataHealthOutlook(health.data) : undefined;
	if (health.isPending || (health.isSuccess && outlook?.tone === "healthy")) return null;
	const critical = health.isError || outlook?.tone === "critical";
	const label = health.isError
		? "系统状态读取失败"
		: outlook && outlook.issueCount > 0
			? `${outlook.issueCount} 条警示`
			: outlook?.intradaySourceOpen
				? "盘中主源熔断"
				: "系统状态异常";
	return (
		<Link
			to="/system"
			data-testid="system-alert-capsule"
			aria-label={`${label}，前往系统页处理`}
			className={`inline-flex h-8 items-center gap-1.5 rounded-md border px-2.5 font-data text-xs font-medium transition-colors focus-visible:outline-2 focus-visible:outline-(--border-focus) ${
				critical
					? "border-(--color-risk-critical-fg)/60 bg-(--color-risk-critical-bg) text-(--color-risk-critical-fg)"
					: "border-(--color-risk-warning-fg)/60 bg-(--color-risk-warning-bg) text-(--color-risk-warning-fg)"
			}`}
		>
			<span aria-hidden="true">⚠</span>
			{label}
		</Link>
	);
}
