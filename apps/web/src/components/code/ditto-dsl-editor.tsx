import { lazy, Suspense } from "react";
import type { DittoDslCodeMirrorProps } from "./ditto-dsl-codemirror";

const LazyDittoDslCodeMirror = lazy(() =>
	import("./ditto-dsl-codemirror").then((mod) => ({ default: mod.DittoDslCodeMirror })),
);

export type DittoDslEditorProps = DittoDslCodeMirrorProps;

/**
 * Lazy-loaded CodeMirror 6 Ditto Polars DSL editor:
 * - Zero initial-bundle footprint (loads inside `vendor-codemirror` chunk on first mount)
 * - Floating cursor-anchored autocomplete (eliminates 160px layout jump)
 * - Bracket matching, line numbers, undo/redo, and inline wavy diagnostics
 */
export function DittoDslEditor(props: DittoDslEditorProps) {
	const fallbackRows = Math.max(2, Math.round((props.minHeightPx ?? 112) / 28));
	return (
		<Suspense
			fallback={
				<textarea
					id={props.id}
					rows={fallbackRows}
					spellCheck={false}
					disabled={props.disabled}
					aria-label={props.ariaLabel}
					placeholder={props.placeholderText}
					value={props.value}
					onChange={(e) => props.onChange(e.target.value)}
					className="w-full resize-none rounded-(--radius-input) border border-(--color-border) bg-(--color-surface-0) p-2.5 font-code text-sm leading-relaxed text-(--color-foreground) placeholder:text-(--color-foreground-tertiary)"
				/>
			}
		>
			<LazyDittoDslCodeMirror {...props} />
		</Suspense>
	);
}
