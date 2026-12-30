import { fireEvent, render, screen } from "@testing-library/react";
import { useLayoutEffect, useState } from "react";
import { expect, it } from "vitest";
import { DittoDateInput } from "./ditto-date-input";

it("keeps the accepted start date when focus moves before passive effects run", () => {
	const changes: string[] = [];
	const displayed: string[] = [];
	function Range() {
		const [start, setStart] = useState("2023-04-02");
		useLayoutEffect(() => {
			if (start === "2024-01-23") {
				displayed.push(screen.getByLabelText<HTMLInputElement>("回测开始日").value);
				screen.getByLabelText("回测结束日").focus();
			}
		}, [start]);
		return (
			<>
				<DittoDateInput
					ariaLabel="回测开始日"
					value={start}
					onChange={(next) => {
						changes.push(next);
						setStart(next);
					}}
				/>
				<input aria-label="回测结束日" />
			</>
		);
	}
	render(<Range />);
	const start = screen.getByLabelText("回测开始日");
	start.focus();
	fireEvent.change(start, { target: { value: "2024-01-23" } });
	expect(changes).toEqual(["2024-01-23"]);
	expect(displayed).toEqual(["2024-01-23"]);
	expect(start).toHaveValue("2024-01-23");
});

it("discards an invalid edit when the parent switches dates and back", () => {
	const ready: boolean[] = [];
	const field = (value: string) => (
		<DittoDateInput onDraftReadyChange={(ok) => ready.push(ok)} ariaLabel="业务日" value={value} onChange={() => {}} />
	);
	const { rerender } = render(field("2024-01-23"));
	const date = screen.getByLabelText("业务日");
	fireEvent.change(date, { target: { value: "2024-02-31" } });
	fireEvent.blur(date);
	expect(date).toHaveAttribute("aria-invalid", "true");
	rerender(field("2024-01-24"));
	expect(date).toHaveValue("2024-01-24");
	expect(ready.at(-1)).toBe(true);
	rerender(field("2024-01-23"));
	expect(date).toHaveValue("2024-01-23");
	expect(date).not.toHaveAttribute("aria-invalid");
});
