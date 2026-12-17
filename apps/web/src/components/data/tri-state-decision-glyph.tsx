export type DecisionGlyphState = "planned" | "simulated" | "booked";

export interface TriStateDecisionGlyphProps {
	readonly state: DecisionGlyphState;
	readonly label?: string | undefined;
	readonly size?: "sm" | "md" | undefined;
	readonly ariaLabel?: string | undefined;
	readonly className?: string | undefined;
}

const GLYPH_SPEC: Readonly<
	Record<DecisionGlyphState, { readonly symbol: string; readonly defaultLabel: string; readonly toneClass: string }>
> = {
	planned: {
		symbol: "○",
		defaultLabel: "计划",
		toneClass: "text-(--brand-accent)",
	},
	simulated: {
		symbol: "◇",
		defaultLabel: "试算",
		toneClass: "text-(--status-warn-fg)",
	},
	booked: {
		symbol: "●",
		defaultLabel: "已成事实",
		toneClass: "text-(--text-primary)",
	},
};

/**
 * V15 Tri-State Decision Grammar:
 * - `○` planned (awaiting execution)
 * - `◇` simulated (what-if / draft)
 * - `●` booked (immutable ledger fact)
 * Shape + text dual encoding preserves 100% meaning under grayscale.
 */
export function TriStateDecisionGlyph({
	state,
	label,
	size = "sm",
	ariaLabel,
	className = "",
}: TriStateDecisionGlyphProps) {
	const spec = GLYPH_SPEC[state];
	const textSize = size === "md" ? "text-sm" : "text-xs";
	const srDescription = ariaLabel ?? `${spec.defaultLabel}${label && label !== spec.defaultLabel ? `：${label}` : ""}`;
	return (
		<span
			data-slot="tri-state-decision-glyph"
			data-testid={`tri-state-glyph-${state}`}
			data-decision-state={state}
			title={srDescription}
			className={`inline-flex items-center gap-1 font-medium whitespace-nowrap ${textSize} ${spec.toneClass} ${className}`.trim()}
		>
			<span aria-hidden="true" className="font-data leading-none">
				{spec.symbol}
			</span>
			{label !== undefined ? <span>{label}</span> : <span className="sr-only">{srDescription}</span>}
		</span>
	);
}
