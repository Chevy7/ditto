import type { ReactNode } from "react";
import { type AccountScopeMode, useUIPreferences } from "../hooks/use-ui-preferences";
import { GlobalCommandButton } from "./global-command-button";
import { ViewPreferencesMenu } from "./view-preferences-menu";

const ACCOUNT_SCOPE_OPTIONS: readonly {
	readonly value: AccountScopeMode;
	readonly label: string;
	readonly dotClass: string;
}[] = [
	{ value: "all", label: "全部", dotClass: "bg-(--text-tertiary)" },
	{ value: "model", label: "模型", dotClass: "bg-(--account-model-fg)" },
	{ value: "paper", label: "Paper", dotClass: "bg-(--account-paper-fg)" },
	{ value: "manual", label: "手工", dotClass: "bg-(--account-manual-fg)" },
];

interface HeaderUtilityBarProps {
	readonly onOpenCommand?: (() => void) | undefined;
	readonly clockPill?: ReactNode;
}

/**
 * V15 right-side 44px topbar utility cluster:
 * 1) 174px executable ⌘K search box
 * 2) Global Active Account Scope switcher (All / Model / Paper / Manual)
 * 3) QueryClock & 4-Wave Health Pill (injected from workflows/app-shell)
 * 4) Inline Mist / Carbon instant theme pair (T shortcut)
 * 5) ViewPreferencesMenu (density, CN/Intl market color, theme)
 */
export function HeaderUtilityBar({ onOpenCommand, clockPill }: HeaderUtilityBarProps) {
	const theme = useUIPreferences((state) => state.theme);
	const setTheme = useUIPreferences((state) => state.setTheme);
	const activeAccountScope = useUIPreferences((state) => state.activeAccountScope);
	const setActiveAccountScope = useUIPreferences((state) => state.setActiveAccountScope);

	return (
		<div className="flex shrink-0 items-center gap-2" data-slot="header-utility-bar">
			<GlobalCommandButton onOpenCommand={onOpenCommand} />
			<fieldset
				aria-label="全局活动账户域"
				data-testid="shell-account-switcher"
				className="m-0 hidden items-center rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-0.5 xl:inline-flex"
			>
				{ACCOUNT_SCOPE_OPTIONS.map((opt) => {
					const active = activeAccountScope === opt.value;
					return (
						<button
							key={opt.value}
							type="button"
							data-testid={`account-scope-${opt.value}`}
							aria-pressed={active}
							onClick={() => setActiveAccountScope(opt.value)}
							className={[
								"inline-flex h-[22px] items-center gap-1 rounded-(--radius-2) px-1.5 text-xs whitespace-nowrap transition-colors duration-(--duration-fast) ease-(--ease-detent)",
								active
									? "bg-(--surface-panel-elevated) font-semibold text-(--text-primary)"
									: "font-medium text-(--text-tertiary) hover:text-(--text-primary)",
							].join(" ")}
						>
							<span aria-hidden="true" className={`inline-block h-1.5 w-1.5 rounded-full ${opt.dotClass}`} />
							<span>{opt.label}</span>
						</button>
					);
				})}
			</fieldset>
			{clockPill}
			<fieldset
				aria-label="主题切换"
				data-testid="shell-theme-pair"
				className="m-0 inline-flex items-center rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-panel-base) p-0.5"
			>
				<button
					type="button"
					data-testid="theme-pair-mist"
					aria-pressed={theme === "mist"}
					title="冰川银雾 (T)"
					onClick={() => setTheme("mist")}
					className={[
						"h-[22px] rounded-(--radius-2) px-2 text-xs whitespace-nowrap transition-colors duration-(--duration-fast) ease-(--ease-detent)",
						theme === "mist"
							? "bg-(--action-primary-bg) font-semibold text-(--action-primary-fg)"
							: "font-medium text-(--text-tertiary) hover:text-(--text-primary)",
					].join(" ")}
				>
					银雾
				</button>
				<button
					type="button"
					data-testid="theme-pair-carbon"
					aria-pressed={theme === "carbon"}
					title="纯炭 (T)"
					onClick={() => setTheme("carbon")}
					className={[
						"h-[22px] rounded-(--radius-2) px-2 text-xs whitespace-nowrap transition-colors duration-(--duration-fast) ease-(--ease-detent)",
						theme === "carbon"
							? "bg-(--action-primary-bg) font-semibold text-(--action-primary-fg)"
							: "font-medium text-(--text-tertiary) hover:text-(--text-primary)",
					].join(" ")}
				>
					纯炭
				</button>
			</fieldset>
			<ViewPreferencesMenu />
		</div>
	);
}
