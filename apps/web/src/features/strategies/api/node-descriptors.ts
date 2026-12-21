/** 流水线节点描述符（Studio 调色板静态数据源；保留至 Phase 3 策略重构）。 */
export interface NodeDescriptorResponse {
	readonly node_type: string;
	readonly version: string;
	readonly category: string;
	readonly display_name: string;
	readonly implementation_key: string;
	readonly config_schema: Readonly<Record<string, string>>;
	readonly default_config: Readonly<Record<string, unknown>>;
	readonly required_datasets: readonly string[];
	readonly capability_tags: readonly string[];
	readonly deterministic: boolean;
}

type BuiltinDescriptorSeed = Omit<
	NodeDescriptorResponse,
	"implementation_key" | "required_datasets" | "capability_tags" | "deterministic"
>;

function builtinDescriptor(seed: BuiltinDescriptorSeed): NodeDescriptorResponse {
	return {
		...seed,
		implementation_key: `${seed.node_type}.v${seed.version}`,
		required_datasets: [],
		capability_tags: ["r3.constrained"],
		deterministic: true,
	};
}

export const BUILTIN_NODE_DESCRIPTORS: readonly NodeDescriptorResponse[] = [
	builtinDescriptor({
		node_type: "legacy.universe",
		version: "1",
		category: "UNIVERSE",
		display_name: "Universe",
		config_schema: { asset_class: "string", benchmark: "string_or_null", universe: "string" },
		default_config: { asset_class: "", benchmark: null, universe: "" },
	}),
	builtinDescriptor({
		node_type: "legacy.factor_set",
		version: "1",
		category: "FACTOR_SET",
		display_name: "Factor Set",
		config_schema: {
			params: "object",
			required_datasets: "string_array",
			signal_expressions: "string_array",
			signal_weights: "number_array",
			template: "string",
		},
		default_config: { params: {}, required_datasets: [], signal_expressions: [], signal_weights: [], template: "" },
	}),
	builtinDescriptor({
		node_type: "builtin.trend_filter",
		version: "1",
		category: "FILTER",
		display_name: "Trend Filter",
		config_schema: { direction: "string", signal_column: "string", threshold: "number" },
		default_config: { direction: "long", signal_column: "signal_value", threshold: 0 },
	}),
	builtinDescriptor({
		node_type: "legacy.scorer",
		version: "1",
		category: "SCORER",
		display_name: "Scorer",
		config_schema: { method: "string", params: "object" },
		default_config: { method: "rank", params: {} },
	}),
	builtinDescriptor({
		node_type: "legacy.selector",
		version: "1",
		category: "SELECTOR",
		display_name: "Selector",
		config_schema: { method: "string", params: "object" },
		default_config: { method: "top_k", params: {} },
	}),
	builtinDescriptor({
		node_type: "legacy.allocator",
		version: "1",
		category: "ALLOCATOR",
		display_name: "Allocator",
		config_schema: { constraints: "object_array" },
		default_config: { constraints: [] },
	}),
	builtinDescriptor({
		node_type: "legacy.execution_assumption",
		version: "1",
		category: "EXECUTION_ASSUMPTION",
		display_name: "Execution Assumption",
		config_schema: { cost_model: "object", default_order_type: "string", frequency: "string", method: "string" },
		default_config: { cost_model: {}, default_order_type: "market", frequency: "D", method: "calendar" },
	}),
	builtinDescriptor({
		node_type: "legacy.validation",
		version: "1",
		category: "VALIDATION",
		display_name: "Validation",
		config_schema: { legacy_contract: "string" },
		default_config: { legacy_contract: "strategy_spec_v1" },
	}),
];

/** 返回内置受治理流水线节点描述符（本地静态清单，无需网络请求）。 */
export function fetchNodeDescriptors(): Promise<NodeDescriptorResponse[]> {
	return Promise.resolve([...BUILTIN_NODE_DESCRIPTORS]);
}
