import { autocompletion, type Completion, type CompletionContext, completionKeymap } from "@codemirror/autocomplete";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { bracketMatching } from "@codemirror/language";
import { EditorState, Prec, StateEffect, StateField } from "@codemirror/state";
import {
	Decoration,
	type DecorationSet,
	EditorView,
	highlightActiveLine,
	keymap,
	lineNumbers,
	MatchDecorator,
	placeholder,
	ViewPlugin,
	type ViewUpdate,
} from "@codemirror/view";
import { type Ref, useEffect, useImperativeHandle, useRef } from "react";
import { DSL_TOKEN_SOURCE, type DslTokenKind, dslTokenKind } from "@/lib/dsl-lexicon";
import type { DittoDslCompletionOption, DittoDslDiagnostic, DittoDslEditorHandle } from "./ditto-dsl-types";

export interface DittoDslCodeMirrorProps {
	readonly ref?: Ref<DittoDslEditorHandle> | undefined;
	readonly id?: string | undefined;
	readonly value: string;
	readonly onChange: (next: string) => void;
	readonly onEvaluate?: (() => void) | undefined;
	readonly completions?: readonly DittoDslCompletionOption[] | undefined;
	readonly diagnostic?: DittoDslDiagnostic | null | undefined;
	readonly placeholderText?: string | undefined;
	readonly ariaLabel: string;
	readonly disabled?: boolean | undefined;
	readonly minHeightPx?: number | undefined;
	readonly showLineNumbers?: boolean | undefined;
	readonly testId?: string | undefined;
	readonly initialSelection?: { readonly anchor: number; readonly head: number } | null | undefined;
	readonly onSelectionChange?: ((sel: { readonly anchor: number; readonly head: number }) => void) | undefined;
}

const CM_CLASS: Record<DslTokenKind, string> = {
	comment: "cm-dsl-comment",
	field: "cm-dsl-field",
	operator: "cm-dsl-operator",
	number: "cm-dsl-number",
	punct: "cm-dsl-punct",
};

const dslDecorator = new MatchDecorator({
	regexp: new RegExp(`#.*|${DSL_TOKEN_SOURCE}`, "g"),
	decoration: (match) => Decoration.mark({ class: CM_CLASS[dslTokenKind(match[0])] }),
});

const dittoDslHighlightPlugin = ViewPlugin.fromClass(
	class {
		decorations: DecorationSet;
		constructor(view: EditorView) {
			this.decorations = dslDecorator.createDeco(view);
		}
		update(update: ViewUpdate) {
			this.decorations = dslDecorator.updateDeco(update, this.decorations);
		}
	},
	{
		decorations: (plugin) => plugin.decorations,
	},
);

const setDiagnosticEffect = StateEffect.define<DittoDslDiagnostic | null>();

const diagnosticMark = Decoration.mark({
	class: "cm-ditto-diagnostic",
});

const diagnosticField = StateField.define<DecorationSet>({
	create() {
		return Decoration.none;
	},
	update(decorations, tr) {
		for (const effect of tr.effects) {
			if (effect.is(setDiagnosticEffect)) {
				const diag = effect.value;
				if (!diag || tr.state.doc.lines === 0) return Decoration.none;
				const lineNum = Math.max(1, Math.min(tr.state.doc.lines, diag.line));
				const line = tr.state.doc.line(lineNum);
				const colOffset = Math.max(0, Math.min(line.length, diag.column - 1));
				const from = line.from + colOffset;
				const remaining = line.text.slice(colOffset);
				const tokenMatch = /^[A-Za-z0-9_.]+/u.exec(remaining);
				const spanLen = Math.max(1, tokenMatch?.[0]?.length ?? 1);
				const to = Math.min(line.to, from + spanLen);
				if (to <= from) {
					return line.length > 0 ? Decoration.set([diagnosticMark.range(line.from, line.to)]) : Decoration.none;
				}
				return Decoration.set([diagnosticMark.range(from, to)]);
			}
		}
		return decorations.map(tr.changes);
	},
	provide: (f) => EditorView.decorations.from(f),
});

function buildEditorTheme(minHeightPx: number) {
	return EditorView.theme({
		"&": {
			backgroundColor: "var(--color-surface-0)",
			color: "var(--color-foreground)",
			fontFamily: "var(--font-code)",
			fontSize: "var(--text-sm)",
			minHeight: `${minHeightPx}px`,
		},
		"&.cm-focused": {
			outline: "2px solid var(--border-focus)",
			outlineOffset: "-2px",
		},
		".cm-scroller": {
			fontFamily: "var(--font-code)",
			lineHeight: "1.55",
			maxHeight: `${Math.max(minHeightPx + 72, 160)}px`,
			overflow: "auto",
		},
		".cm-content": {
			padding: "8px 10px",
			caretColor: "var(--brand-accent)",
		},
		".cm-gutters": {
			backgroundColor: "var(--color-surface-strip)",
			color: "var(--color-foreground-tertiary)",
			borderRight: "1px solid var(--color-border-subtle)",
			fontFamily: "var(--font-data)",
			fontSize: "var(--text-xs)",
		},
		".cm-activeLine": {
			backgroundColor: "var(--overlay-3)",
		},
		".cm-activeLineGutter": {
			backgroundColor: "var(--overlay-4)",
			color: "var(--color-foreground-secondary)",
		},
		".cm-matchingBracket": {
			backgroundColor: "var(--brand-accent-subtle)",
			outline: "1px solid var(--brand-accent)",
		},
		".cm-dsl-field": {
			color: "var(--brand-accent)",
			fontWeight: "500",
		},
		".cm-dsl-operator": {
			color: "var(--chart-run-2)",
			fontWeight: "500",
		},
		".cm-dsl-number": {
			color: "var(--color-foreground)",
		},
		".cm-dsl-punct": {
			color: "var(--color-foreground-secondary)",
		},
		".cm-dsl-comment": {
			color: "var(--color-foreground-tertiary)",
			fontStyle: "italic",
		},
		".cm-ditto-diagnostic": {
			textDecoration: "underline wavy var(--color-risk-critical-fg)",
			textUnderlineOffset: "2px",
		},
		".cm-tooltip": {
			border: "1px solid var(--color-border-strong)",
			backgroundColor: "var(--color-surface-overlay)",
			color: "var(--color-foreground)",
			borderRadius: "var(--radius-4)",
			boxShadow: "var(--interaction-popover-shadow)",
			zIndex: "var(--z-popover)",
		},
		".cm-tooltip-autocomplete > ul": {
			fontFamily: "var(--font-code)",
			fontSize: "var(--text-xs)",
			maxHeight: "200px",
		},
		".cm-tooltip-autocomplete > ul > li[aria-selected]": {
			backgroundColor: "var(--interaction-selected-bg)",
			color: "var(--color-foreground)",
		},
		".cm-completionDetail": {
			color: "var(--color-foreground-secondary)",
			fontStyle: "normal",
			marginLeft: "8px",
		},
		".cm-placeholder": {
			color: "var(--color-foreground-tertiary)",
		},
	});
}

export function DittoDslCodeMirror({
	ref,
	id,
	value,
	onChange,
	onEvaluate,
	completions = [],
	diagnostic = null,
	placeholderText,
	ariaLabel,
	disabled = false,
	minHeightPx = 112,
	showLineNumbers = true,
	testId = "ditto-dsl-codemirror",
	initialSelection = null,
	onSelectionChange,
}: DittoDslCodeMirrorProps) {
	const containerRef = useRef<HTMLDivElement | null>(null);
	const viewRef = useRef<EditorView | null>(null);
	const initialValueRef = useRef(value);
	initialValueRef.current = value;
	const initialDiagnosticRef = useRef(diagnostic);
	initialDiagnosticRef.current = diagnostic;
	const initialSelectionRef = useRef(initialSelection);
	const onChangeRef = useRef(onChange);
	onChangeRef.current = onChange;
	const onEvaluateRef = useRef(onEvaluate);
	onEvaluateRef.current = onEvaluate;
	const onSelectionChangeRef = useRef(onSelectionChange);
	onSelectionChangeRef.current = onSelectionChange;
	const completionsRef = useRef(completions);
	completionsRef.current = completions;

	useImperativeHandle(
		ref,
		() => ({
			insertAtCursor(snippet: string) {
				const view = viewRef.current;
				if (!view) return;
				const { from, to } = view.state.selection.main;
				const nextCursor = snippet.endsWith("()") ? from + snippet.length - 1 : from + snippet.length;
				view.dispatch({
					changes: { from, to, insert: snippet },
					selection: { anchor: nextCursor },
				});
				view.focus();
			},
			focus() {
				viewRef.current?.focus();
			},
		}),
		[],
	);

	useEffect(() => {
		const host = containerRef.current;
		if (!host) return;

		const completionSource = (context: CompletionContext) => {
			const word = context.matchBefore(/[A-Za-z0-9_.]+/);
			if (!word && !context.explicit) return null;
			const token = word?.text.toLowerCase() ?? "";
			if (!context.explicit && token.length < 2) return null;
			const options: Completion[] = completionsRef.current
				.filter(
					(item) =>
						token.length === 0 ||
						item.label.toLowerCase().includes(token) ||
						item.detail.toLowerCase().includes(token) ||
						item.insertText.toLowerCase().includes(token),
				)
				.slice(0, 16)
				.map((item) => ({
					label: item.label,
					detail: item.detail,
					info: item.meta,
					type: item.kind === "operator" ? "function" : "variable",
					apply(view, _completion, from, to) {
						const cursor = item.insertText.endsWith("()")
							? from + item.insertText.length - 1
							: from + item.insertText.length;
						view.dispatch({
							changes: { from, to, insert: item.insertText },
							selection: { anchor: cursor },
						});
					},
				}));
			if (options.length === 0) return null;
			return {
				from: word ? word.from : context.pos,
				options,
				validFor: /^[A-Za-z0-9_.]*$/,
			};
		};

		const state = EditorState.create({
			doc: initialValueRef.current,
			...(initialSelectionRef.current
				? {
						selection: {
							anchor: Math.min(initialSelectionRef.current.anchor, initialValueRef.current.length),
							head: Math.min(initialSelectionRef.current.head, initialValueRef.current.length),
						},
					}
				: {}),
			extensions: [
				...(showLineNumbers ? [lineNumbers()] : []),
				highlightActiveLine(),
				bracketMatching(),
				history(),
				dittoDslHighlightPlugin,
				diagnosticField,
				autocompletion({
					override: [completionSource],
					activateOnTyping: true,
					closeOnBlur: true,
				}),
				Prec.highest(
					keymap.of([
						{
							key: "Mod-Enter",
							run: () => {
								onEvaluateRef.current?.();
								return true;
							},
						},
					]),
				),
				EditorView.domEventHandlers({
					keydown(event) {
						// Ignore IME composition commits (Chinese Pinyin Enter / Esc)
						if (event.isComposing || event.keyCode === 229) {
							return false;
						}
						if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
							event.preventDefault();
							onEvaluateRef.current?.();
							return true;
						}
						return false;
					},
				}),
				keymap.of([...completionKeymap, ...defaultKeymap, ...historyKeymap]),
				EditorView.lineWrapping,
				EditorState.readOnly.of(disabled),
				EditorView.editable.of(!disabled),
				EditorView.contentAttributes.of({
					"aria-label": ariaLabel,
					...(id ? { id } : {}),
				}),
				...(placeholderText ? [placeholder(placeholderText)] : []),
				buildEditorTheme(minHeightPx),
				EditorView.updateListener.of((update) => {
					if (update.docChanged) {
						onChangeRef.current(update.state.doc.toString());
					}
					if (update.selectionSet) {
						const main = update.state.selection.main;
						onSelectionChangeRef.current?.({ anchor: main.anchor, head: main.head });
					}
				}),
			],
		});

		const view = new EditorView({ state, parent: host });
		viewRef.current = view;
		if (initialDiagnosticRef.current) {
			view.dispatch({ effects: setDiagnosticEffect.of(initialDiagnosticRef.current) });
		}

		return () => {
			view.destroy();
			viewRef.current = null;
		};
	}, [ariaLabel, disabled, id, minHeightPx, placeholderText, showLineNumbers]);

	// Synchronize external value updates (presets / catalog derive / reset) without recreating view
	useEffect(() => {
		const view = viewRef.current;
		if (!view) return;
		const currentDoc = view.state.doc.toString();
		if (currentDoc !== value) {
			view.dispatch({
				changes: { from: 0, to: currentDoc.length, insert: value },
			});
		}
	}, [value]);

	// Synchronize inline wavy diagnostic squiggle
	useEffect(() => {
		const view = viewRef.current;
		if (!view) return;
		view.dispatch({ effects: setDiagnosticEffect.of(diagnostic ?? null) });
	}, [diagnostic]);

	return (
		<div
			ref={containerRef}
			data-testid={testId}
			className="overflow-hidden rounded-(--radius-input) border border-(--color-border) bg-(--color-surface-0)"
		/>
	);
}
