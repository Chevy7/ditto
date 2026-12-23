import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { adaptDataLineageSummary, DataLineageCapsule, describeDataLineageCapsule } from "./data-lineage-capsule";

describe("DataLineageCapsule", () => {
	it("renders statutory-only capsule and opens popover with lineage details", async () => {
		const user = userEvent.setup();
		const vm = adaptDataLineageSummary({
			aligned_business_date: "2026-03-20",
			max_lake_generation_id: 42,
			referenced_dataset_count: 6,
			authority_tiers: ["statutory_exchange"],
			emergency_provenance_datasets: [],
			degraded_datasets: [],
			macro_carry_forward_days: null,
		});
		render(<DataLineageCapsule summary={vm} scopeLabel="核心趋势" />);

		const btn = screen.getByTestId("data-lineage-capsule");
		expect(btn).toHaveTextContent("法定源齐备 (6/6)");
		expect(btn).toHaveAttribute("data-lineage-tone", "ok");

		await user.click(btn);
		expect(await screen.findByText("核心趋势 · 数据可信度溯源")).toBeInTheDocument();
		expect(screen.getByText("代际 #42")).toBeInTheDocument();
		expect(screen.getByText("2026-03-20")).toBeInTheDocument();
	});

	it("prioritizes emergency provenance, degraded L3, vendor_modeled, and official_macro states", () => {
		expect(
			describeDataLineageCapsule({
				alignedBusinessDate: "2026-03-20",
				maxLakeGenerationId: 50,
				referencedDatasetCount: 4,
				authorityTiers: ["statutory_exchange"],
				emergencyProvenanceDatasets: ["eq_bar_daily"],
				degradedDatasets: ["eq_chip_distribution_daily"],
				macroCarryForwardDays: null,
			}),
		).toMatchObject({ tone: "danger", label: "应急行情源 (1/4)" });

		expect(
			describeDataLineageCapsule({
				alignedBusinessDate: "2026-03-20",
				maxLakeGenerationId: 50,
				referencedDatasetCount: 4,
				authorityTiers: ["statutory_exchange", "vendor_modeled"],
				emergencyProvenanceDatasets: [],
				degradedDatasets: ["eq_chip_distribution_daily"],
				macroCarryForwardDays: null,
			}),
		).toMatchObject({ tone: "warn", label: "辅助表 L3 降级 (3/4)" });

		expect(
			describeDataLineageCapsule({
				alignedBusinessDate: "2026-03-20",
				maxLakeGenerationId: 50,
				referencedDatasetCount: 3,
				authorityTiers: ["statutory_exchange", "vendor_modeled"],
				emergencyProvenanceDatasets: [],
				degradedDatasets: [],
				macroCarryForwardDays: null,
			}),
		).toMatchObject({ tone: "info", label: "含估算筹码/资金流因子 (3/3)" });

		expect(
			describeDataLineageCapsule({
				alignedBusinessDate: "2026-03-15",
				maxLakeGenerationId: 50,
				referencedDatasetCount: 3,
				authorityTiers: ["statutory_exchange", "official_macro"],
				emergencyProvenanceDatasets: [],
				degradedDatasets: [],
				macroCarryForwardDays: 5,
			}),
		).toMatchObject({ tone: "ok", label: "法定+宏观源齐备 (3/3) · 宏观顺延 5 日" });
	});

	it("returns null when summary is missing or references zero datasets", () => {
		const { container } = render(<DataLineageCapsule summary={null} />);
		expect(container).toBeEmptyDOMElement();
	});
});
