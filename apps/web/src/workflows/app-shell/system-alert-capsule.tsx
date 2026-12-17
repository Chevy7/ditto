import { Link } from "@tanstack/react-router";
import { useSystemDataHealth } from "@/features/system";

/**
 * "N 条警示" capsule of the V15 top bar: every data-readiness use the system reports as
 * anything but ready, linking to /system where each of them is handled. It stays silent
 * while the system is healthy.
 *
 * shortcut: data-health anomalies only, until a light risk/DQ aggregate endpoint exists.
 */
export function SystemAlertCapsule() {
	const health = useSystemDataHealth();
	if (health.isPending || (health.isSuccess && health.data.overall_status === "healthy")) return null;
	const critical = health.isError || health.data?.overall_status === "critical";
	const issues = (health.data?.use_readiness ?? []).filter((use) => use.status !== "ready").length;
	const label = health.isError ? "系统状态读取失败" : issues > 0 ? `${issues} 条警示` : "系统状态异常";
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
