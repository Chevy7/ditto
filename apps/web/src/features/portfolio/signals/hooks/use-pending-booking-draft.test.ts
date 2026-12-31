import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { buildDraftTaskSlot, writeScopedSessionDraft } from "@/lib/scoped-session-draft";
import { usePendingBookingDraft } from "./use-pending-booking-draft";

const first = {
	task: "signal-plan-draft",
	accountId: "manual-a",
	objectId: "plan-one",
	clockKey: "2026-06-02:CLOSE",
	version: 2,
};
afterEach(() => sessionStorage.clear());

it("keeps charges on their own account and plan, and requires new input after a clock or version conflict", () => {
	const { result, rerender } = renderHook((scope) => usePendingBookingDraft(scope, "成交"), { initialProps: first });
	expect(result.current).toMatchObject({ fees: "0.00", tax: "0.00", valid: true });
	act(() => result.current.update("fees", "5.00"));
	act(() => result.current.update("tax", "16.04"));
	for (const other of [
		{ ...first, accountId: "manual-b" },
		{ ...first, objectId: "plan-two" },
	]) {
		rerender(other);
		expect(result.current).toMatchObject({ fees: "0.00", tax: "0.00" });
		act(() => result.current.update("fees", "7"));
		rerender({ ...first });
		expect(result.current).toMatchObject({ fees: "5.00", tax: "16.04", valid: true });
	}
	for (const changed of [
		{ ...first, version: 3 },
		{ ...first, clockKey: "2026-06-02:PRE_OPEN" },
	]) {
		rerender(changed);
		expect(result.current).toMatchObject({ fees: "", tax: "", valid: false });
		expect(result.current.notice).toBeTruthy();
	}
});

it("does not turn an unreadable charge draft into an approved zero", () => {
	const read = () => renderHook(() => usePendingBookingDraft(first, "成交"));
	const { result, unmount } = read();
	const { scope } = result.current;
	unmount();
	writeScopedSessionDraft(scope, { fees: 5, tax: null }, "成交");
	expect(read().result.current.valid).toBe(false);
	for (const raw of ["{", "{}", ""]) {
		sessionStorage.setItem(buildDraftTaskSlot(scope.task), raw);
		expect(read().result.current).toMatchObject({ storageUnprotected: true, valid: false });
	}
});
