import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { ASharesPage } from "@/workflows/market-pages";

function wrapper() {
	const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
	return ({ children }: { children: ReactNode }) => (
		<QueryClientProvider client={client}>{children}</QueryClientProvider>
	);
}

describe("ASharesPage", () => {
	it("按交易所展示活跃 A 股身份覆盖", async () => {
		render(<ASharesPage />, { wrapper: wrapper() });

		await expect(screen.findByText("A 股身份覆盖")).resolves.toBeInTheDocument();
		await expect(screen.findByText("贵州茅台")).resolves.toBeInTheDocument();
		await expect(screen.findByText("宁德时代")).resolves.toBeInTheDocument();
	});

	it("不会把 metadata 列表冒充收盘快照且不展示假操作弹窗", async () => {
		render(<ASharesPage />, { wrapper: wrapper() });
		await expect(screen.findByText(/价格与涨跌未查询/)).resolves.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "AI 解读" })).not.toBeInTheDocument();
		expect(screen.queryByRole("button", { name: "北向资金" })).not.toBeInTheDocument();
	});
});
