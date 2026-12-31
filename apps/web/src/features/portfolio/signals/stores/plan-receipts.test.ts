import { afterEach, expect, it, vi } from "vitest";

const slot = "ditto.signal-plan.receipts.v1";
const first = JSON.stringify(["manual-a", "2026-06-02", "cash-sell"]);
const other = JSON.stringify(["manual-b", "2026-06-02", "cash-sell"]);
const confirmation = {
	kind: "confirm",
	planId: "sale",
	version: 2,
	draftVersion: 1,
	shares: 300,
	price: 106.9,
	executedAt: "10:13:38",
} as const;

async function reload() {
	vi.resetModules();
	return import("./plan-receipts");
}
afterEach(() => {
	vi.restoreAllMocks();
	sessionStorage.removeItem(slot);
});

it("keeps exact charges after an interrupted booking and rejects incomplete or invalid amounts", async () => {
	const { updatePlanReceipt } = await reload();
	const intent = {
		kind: "ledger",
		key: "sell-1",
		targetLegId: null,
		planId: "sale",
		version: 3,
		legSequence: 1,
		shares: 300,
		price: "106.90",
		fees: "5.00",
		tax: "16.04",
		executedAt: "10:13:38",
	} as const;
	updatePlanReceipt(first, { kind: "submitting", intent });
	expect((await reload()).usePlanReceipts.getState().pending.get(first)).toEqual(intent);
	for (const changes of [
		{ price: "0x3c" },
		{ price: " 60" },
		{ fees: undefined },
		{ tax: null },
		{ fees: -1 },
		{ tax: "1.001" },
	]) {
		sessionStorage.setItem(slot, JSON.stringify([[first, { ...intent, ...changes }]]));
		expect((await reload()).usePlanReceipts.getState().storage).toBe("invalid");
	}
});

it("recovers an interrupted confirmation as a pending lookup and clears only the verified account", async () => {
	const { updatePlanReceipt } = await reload();
	const reversal = {
		kind: "ledger",
		key: "unique",
		eventId: "event",
		targetLegId: "leg",
		planId: "other",
		version: 4,
	} as const;
	updatePlanReceipt(first, { kind: "submitting", intent: confirmation });
	updatePlanReceipt(other, reversal);
	const restored = await reload();
	expect(restored.usePlanReceipts.getState().pending.get(first)).toEqual(confirmation);
	restored.updatePlanReceipt(first, null);
	const next = await reload();
	expect(Array.from(next.usePlanReceipts.getState().pending)).toEqual([[other, reversal]]);
	next.updatePlanReceipt(other, null);
	expect(sessionStorage.getItem(slot)).toBeNull();
});

it("rereads a temporarily unreadable slot before saving a different account", async () => {
	sessionStorage.setItem(slot, JSON.stringify([[first, confirmation]]));
	const denied = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
		throw new DOMException("SecurityError");
	});
	const store = await reload();
	expect(store.usePlanReceipts.getState().storage).toBe("unread");
	store.updatePlanReceipt(other, confirmation);
	denied.mockRestore();
	expect(sessionStorage.getItem(slot)).toBe(JSON.stringify([[first, confirmation]]));
	store.updatePlanReceipt(other, confirmation);
	const restored = await reload();
	expect(restored.usePlanReceipts.getState().pending.get(first)).toEqual(confirmation);
	expect(restored.usePlanReceipts.getState().pending.get(other)).toEqual(confirmation);
});

it.each([
	JSON.stringify([[JSON.stringify(["manual-a", "2026-02-30", "cash-sell"]), confirmation]]),
	"broken",
	"{}",
	JSON.stringify([
		[first, confirmation],
		[first, confirmation],
	]),
	JSON.stringify([[JSON.stringify(["manual-a", "cash-sell"]), confirmation]]),
	JSON.stringify([[first, { ...confirmation, shares: 0 }]]),
	JSON.stringify([[first, { ...confirmation, executedAt: "12:60:00" }]]),
	JSON.stringify([[first, { ...confirmation, kind: "ledger", key: "", targetLegId: null }]]),
])("blocks damaged records without overwriting evidence #%#", async (raw) => {
	sessionStorage.setItem(slot, raw);
	const { updatePlanReceipt, usePlanReceipts } = await reload();
	expect(usePlanReceipts.getState().storage).toBe("invalid");
	updatePlanReceipt(first, null);
	expect(sessionStorage.getItem(slot)).toBe(raw);
});

it("retains a pending write in memory and reports unavailable storage", async () => {
	const { updatePlanReceipt, usePlanReceipts } = await reload();
	vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
		throw new DOMException("QuotaExceededError");
	});
	updatePlanReceipt(first, confirmation);
	expect(usePlanReceipts.getState().storage).toBe("unavailable");
	expect(usePlanReceipts.getState().pending.get(first)).toEqual(confirmation);
});
