import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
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
});
