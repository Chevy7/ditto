import { act, fireEvent, render, screen } from "@testing-library/react";
import { createRef } from "react";
import { describe, expect, it, vi } from "vitest";
import { DittoDslCodeMirror } from "./ditto-dsl-codemirror";
import { DittoDslEditor } from "./ditto-dsl-editor";
import type { DittoDslEditorHandle } from "./ditto-dsl-types";

describe("DittoDslCodeMirror & lazy DittoDslEditor (Batch A2B)", () => {
	it("mounts CodeMirror 6 with syntax highlighting, imperative insertAtCursor, external value sync, and inline diagnostic squiggle", () => {
		const onChange = vi.fn();
		const onEvaluate = vi.fn();
		const ref = createRef<DittoDslEditorHandle>();

		const { rerender, container } = render(
			<DittoDslCodeMirror
				ref={ref}
				value="ret = eq.close / ts_delay(eq.close, 20) - 1"
				onChange={onChange}
				onEvaluate={onEvaluate}
				ariaLabel="Polars 跨表 DSL 表达式"
				completions={[
					{ kind: "field", insertText: "eq.close", label: "eq.close", detail: "收盘价", meta: "日频" },
					{ kind: "operator", insertText: "ts_slope()", label: "ts_slope(x, d)", detail: "斜率", meta: "时序" },
				]}
				diagnostic={null}
			/>,
		);

		const cmRoot = screen.getByTestId("ditto-dsl-codemirror");
		expect(cmRoot.querySelector(".cm-editor")).not.toBeNull();
		expect(cmRoot.querySelector(".cm-gutters")).not.toBeNull();
		const textbox = screen.getByRole("textbox", { name: "Polars 跨表 DSL 表达式" });
		expect(textbox).toHaveTextContent("ret = eq.close / ts_delay(eq.close, 20) - 1");

		// Imperative focus + cursor insertion (used by Schema Dictionary click-to-insert)
		act(() => {
			ref.current?.focus();
			ref.current?.insertAtCursor("ts_slope()");
		});
		expect(onChange).toHaveBeenCalled();
		expect(onChange.mock.calls.at(-1)?.[0]).toContain("ts_slope()");

		// Ctrl+Enter triggers onEvaluate shortcut cleanly
		fireEvent.keyDown(textbox, { key: "Enter", ctrlKey: true });
		expect(onEvaluate).toHaveBeenCalled();

		// External value sync + inline diagnostic decoration
		rerender(
			<DittoDslCodeMirror
				ref={ref}
				value={"a = eq.close;\nb = bad_op(a)"}
				onChange={onChange}
				onEvaluate={onEvaluate}
				ariaLabel="Polars 跨表 DSL 表达式"
				diagnostic={{ line: 2, column: 5, message: "unknown operator bad_op" }}
			/>,
		);
		expect(screen.getByRole("textbox", { name: "Polars 跨表 DSL 表达式" })).toHaveTextContent("bad_op");
		expect(container.querySelector(".cm-ditto-diagnostic")).not.toBeNull();
	});

	it("decorates the ext. external-signal prefix as a field", () => {
		const { container } = render(
			<DittoDslCodeMirror value="a = ext.lgbm_alpha_v1 + eq.close" onChange={() => {}} ariaLabel="DSL" />,
		);
		expect(Array.from(container.querySelectorAll(".cm-dsl-field")).map((node) => node.textContent)).toEqual([
			"ext.lgbm_alpha_v1",
			"eq.close",
		]);
	});

	it("lazy-loads CodeMirror 6 through DittoDslEditor without blocking initial render", async () => {
		const onChange = vi.fn();
		render(
			<DittoDslEditor value="cs_rank(eq.close)" onChange={onChange} ariaLabel="策略打分公式" testId="lazy-dsl-cm" />,
		);
		const mounted = await screen.findByTestId("lazy-dsl-cm");
		expect(mounted.querySelector(".cm-editor")).not.toBeNull();
	});
});
