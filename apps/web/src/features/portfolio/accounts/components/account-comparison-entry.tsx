/**
 * 「进入三账户比较」按需入口（票 777）。
 *
 * 从独立账户工作面跳到共同区间比较面，并把当前账户身份经
 * `comparisonFocus` 参数预填对应腿；缺失的腿在比较面按占位解释，
 * 不阻塞已有腿。纯链接、只读，不携带任何写路径。
 */

export type ComparisonFocusKind = "manual" | "paper" | "model";

export function comparisonFocusHref(
	kind: ComparisonFocusKind,
	identity: {
		readonly accountId?: string | undefined;
		readonly sessionId?: string | undefined;
		readonly strategyId?: string | undefined;
	},
): string {
	const params = new URLSearchParams({ tab: "model", mode: "comparison" });
	if (kind === "paper") {
		params.set("comparisonFocus", `paper:${identity.accountId ?? ""}`);
		if (identity.sessionId) params.set("paperSession", identity.sessionId);
	} else if (kind === "manual") {
		params.set("comparisonFocus", `manual:${identity.accountId ?? ""}`);
	} else {
		params.set("comparisonFocus", `model:${identity.strategyId ?? ""}`);
	}
	return `/portfolio/accounts?${params.toString()}`;
}

export function AccountComparisonEntry({
	kind,
	identity,
}: {
	readonly kind: ComparisonFocusKind;
	readonly identity: {
		readonly accountId?: string | undefined;
		readonly sessionId?: string | undefined;
		readonly strategyId?: string | undefined;
	};
}) {
	const href = comparisonFocusHref(kind, identity);
	const label = kind === "manual" ? "实盘账户" : kind === "paper" ? "模拟账户" : "策略目标";
	return (
		<a
			href={href}
			data-testid={`account-comparison-entry-${kind}`}
			className="rounded-(--radius-sm) border border-(--color-border-subtle) bg-(--color-surface-strip) px-2.5 py-1 text-xs font-medium text-(--color-foreground) hover:bg-(--interaction-hover-subtle-bg)"
		>
			进入三账户比较（{label} · 需历史数据版本）
		</a>
	);
}
