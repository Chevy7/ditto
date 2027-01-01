import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { AccountIdentityStrip } from "./account-identity-strip";

describe("AccountIdentityStrip", () => {
	it.each([
		["model", "MODEL"],
		["paper", "PAPER"],
		["manual", "MANUAL"],
	] as const)("keeps %s identity explicit with account name before copyable id", (kind, label) => {
		render(<AccountIdentityStrip kind={kind} accountId={`${kind}-a`} accountName="核心组合" />);

		expect(screen.getByText(label)).toBeInTheDocument();
		expect(screen.getByText("核心组合")).toBeInTheDocument();
		expect(screen.getByRole("button", { name: `复制账户 ID ${kind}-a` })).toBeInTheDocument();
	});

	it("copies account id to clipboard and resets button text after timeout", async () => {
		vi.useFakeTimers();
		const writeText = vi.fn().mockResolvedValue(undefined);
		const originalClipboard = navigator.clipboard;
		Object.defineProperty(navigator, "clipboard", {
			configurable: true,
			value: { writeText },
		});
		try {
			render(<AccountIdentityStrip kind="manual" accountId="manual-a" accountName="核心组合" />);
			fireEvent.click(screen.getByRole("button", { name: "复制账户 ID manual-a" }));
			await act(async () => {});
			expect(writeText).toHaveBeenCalledWith("manual-a");
			expect(screen.getByText("已复制")).toBeInTheDocument();
			act(() => {
				vi.advanceTimersByTime(1600);
			});
			expect(screen.getByText("manual-a")).toBeInTheDocument();
		} finally {
			Object.defineProperty(navigator, "clipboard", {
				configurable: true,
				value: originalClipboard,
			});
			vi.useRealTimers();
		}
	});
});
