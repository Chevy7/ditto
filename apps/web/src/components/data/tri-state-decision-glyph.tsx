import { DittoIcon, type QuantGlyphName } from "@/components/ui/ditto-icon";

export type DecisionGlyphState = "planned" | "simulated" | "booked";

export interface TriStateDecisionGlyphProps {
	readonly state: DecisionGlyphState;
	readonly label?: string | undefined;
	readonly size?: "sm" | "md" | undefined;
	readonly ariaLabel?: string | undefined;
	readonly className?: string | undefined;
}

const GLYPH_SPEC: Readonly<
	Record<
		DecisionGlyphState,
		{ readonly icon: QuantGlyphName; readonly defaultLabel: string; readonly toneClass: string }
	>
> = {
	planned: {
		icon: "decision-plan",
		defaultLabel: "计划",
		toneClass: "text-(--brand-accent)",
	},
	simulated: {
		icon: "decision-live",
		defaultLabel: "试算",
		toneClass: "text-(--status-warn-fg)",
	},
	booked: {
		icon: "decision-booked",
		defaultLabel: "已成事实",
		toneClass: "text-(--text-primary)",
	},
};

/**
 * V15 Tri-State Decision Grammar (pixel-aligned 16×16 SVG, zero bare Unicode drift):
 * - planned (hollow circle, awaiting execution)
 * - simulated (diamond, what-if / draft)
 * - booked (solid disc, immutable ledger fact)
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
	const iconSize = size === "md" ? 14 : 12;
	const srDescription = ariaLabel ?? `${spec.defaultLabel}${label && label !== spec.defaultLabel ? `：${label}` : ""}`;
	return (
		<span
			data-slot="tri-state-decision-glyph"
			data-testid={`tri-state-glyph-${state}`}
			data-decision-state={state}
			title={srDescription}
			className={`inline-flex items-center gap-1 font-medium whitespace-nowrap ${textSize} ${spec.toneClass} ${className}`.trim()}
		>
			<DittoIcon name={spec.icon} size={iconSize} className="shrink-0" />
			{label !== undefined ? <span>{label}</span> : <span className="sr-only">{srDescription}</span>}
		</span>
	);
}
