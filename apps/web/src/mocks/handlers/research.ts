import { HttpResponse, http, type RequestHandler } from "msw";
import { mockFactorCatalog } from "../fixtures/factor-catalog-live";
import { mockReviewPacket } from "../fixtures/review-live";

export const researchHandlers: RequestHandler[] = [
	http.get("/api/v1/research/factors", () => HttpResponse.json({ data: mockFactorCatalog })),

	// Strategy governance review-packet lookup (retained until Phase 3 strategy cleanup).
	http.get("/api/v1/research/experiments/:experimentId/review-packet", ({ params }) => {
		const experimentId = String(params["experimentId"]);
		if (experimentId !== mockReviewPacket.experiment_id) {
			return new HttpResponse(null, { status: 404 });
		}
		return HttpResponse.json({ data: mockReviewPacket });
	}),

	// 研究判断默认空列表（比较视图保存旅程由用例内 server.use 覆盖）。
	http.get("/api/v1/research/judgments", () => HttpResponse.json({ data: [] })),

	// Phase 2 Batch 2B Factor Lab v2 endpoints
	http.get("/api/v1/research/factors/schema-dictionary", () =>
		HttpResponse.json({
			data: {
				fields: [
					{
						name: "eq.close",
						namespace: "eq",
						label: "收盘价",
						unit: "CNY",
						dataset: "equity_daily",
						wave: "W1",
						pit_rule: "POST_CLOSE",
					},
					{
						name: "fin.roe_ttm",
						namespace: "fin",
						label: "ROE TTM",
						unit: "%",
						dataset: "equity_financial_ttm",
						wave: "W1",
						pit_rule: "available_date<=trade_date",
					},
					{
						name: "etf.close",
						namespace: "etf",
						label: "ETF 收盘价",
						unit: "CNY",
						dataset: "etf_daily",
						wave: "W1",
						pit_rule: "POST_CLOSE",
					},
					{
						name: "macro.cn10y_yield",
						namespace: "macro",
						label: "中债10年到期收益率",
						unit: "%",
						dataset: "macro_rates",
						wave: "W1",
						pit_rule: "published_at<=as_of",
					},
				],
				operators: [
					{
						name: "ts_slope",
						category: "time_series",
						signature: "ts_slope(x, w)",
						description: "滚动线性回归斜率",
						min_args: 2,
						max_args: 2,
					},
					{
						name: "cs_rank",
						category: "cross_section",
						signature: "cs_rank(x)",
						description: "截面分位排名",
						min_args: 1,
						max_args: 1,
					},
				],
			},
		}),
	),
	http.get("/api/v1/research/factors/presets", () =>
		HttpResponse.json({
			data: [
				{
					preset_id: "etf-slope-r2",
					name: "ETF 斜率×R²动量",
					expression: "ts_slope(etf.close, 20) * ts_r2(etf.close, 20)",
					description: "ETF 趋势动量质量复合",
					asset_class: "etf",
					holding_period: 5,
					n_quantiles: 5,
				},
				{
					preset_id: "small-cap-quality-rev",
					name: "小市值质量反转",
					expression: "cs_rank(fin.roe_ttm) - cs_rank(eq.close / ts_delay(eq.close, 20) - 1)",
					description: "基本面质量叠加 20 日短期反转",
					asset_class: "stock",
					holding_period: 5,
					n_quantiles: 5,
				},
				{
					preset_id: "etf-flow-accel",
					name: "ETF 份额流加速度",
					expression: "cs_rank(etf_share_flow_accel_5d)",
					description: "申赎份额变化加速度",
					asset_class: "etf",
					holding_period: 5,
					n_quantiles: 5,
				},
			],
		}),
	),
];
