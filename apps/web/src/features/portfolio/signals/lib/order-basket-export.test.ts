import { describe, expect, it } from "vitest";
import { formatOrderBasketCsv, type OrderBasketRowInput } from "./order-basket-export";

const SAMPLE_ROWS: readonly OrderBasketRowInput[] = [
	{
		tsCode: "600519.SH",
		name: "贵州茅台",
		side: "buy",
		quantity: 100,
		price: 1520.5,
		priceIncrement: 0.01,
		strategyName: "价值动量",
	},
	{
		tsCode: "510300.SH",
		name: "沪深300ETF",
		side: "sell",
		quantity: 1000,
		price: 3.92,
		priceIncrement: 0.001,
		strategyName: "ETF轮动",
	},
];

describe("order-basket-export (QMT / PTrade / THS / EastMoney)", () => {
	it("formats QMT CSV with UTF-8 BOM, ts_code, side, limit price type, and strategy note", () => {
		const csv = formatOrderBasketCsv("qmt", SAMPLE_ROWS);
		expect(csv.startsWith("\uFEFF")).toBe(true);
		const lines = csv.slice(1).split("\n");
		expect(lines[0]).toBe("证券代码,买卖方向,委托数量,委托价格,价格类型,策略备注");
		expect(lines[1]).toBe("600519.SH,买入,100,1520.50,限价,价值动量");
		expect(lines[2]).toBe("510300.SH,卖出,1000,3.920,限价,ETF轮动");
	});

	it("formats PTrade CSV with numeric 1=buy / 2=sell direction codes", () => {
		const csv = formatOrderBasketCsv("ptrade", SAMPLE_ROWS, { includeBom: false });
		const lines = csv.split("\n");
		expect(lines[0]).toBe("代码,方向,数量,价格,策略名称");
		expect(lines[1]).toBe("600519.SH,1,100,1520.50,价值动量");
		expect(lines[2]).toBe("510300.SH,2,1000,3.920,ETF轮动");
	});

	it("formats THS and EastMoney CSVs with 6-digit bare codes and security names", () => {
		const thsLines = formatOrderBasketCsv("ths", SAMPLE_ROWS, { includeBom: false }).split("\n");
		expect(thsLines[0]).toBe("证券代码,证券名称,方向,数量,价格");
		expect(thsLines[1]).toBe("600519,贵州茅台,买入,100,1520.50");

		const emLines = formatOrderBasketCsv("eastmoney", SAMPLE_ROWS, { includeBom: false }).split("\n");
		expect(emLines[0]).toBe("股票代码,股票名称,买卖方向,委托数量,委托价格");
		expect(emLines[2]).toBe("510300,沪深300ETF,卖出,1000,3.920");
	});
});

it.each(["qmt", "ptrade", "ths", "eastmoney"] as const)(
	"keeps the actual ETF tick and gross amount in %s file and clipboard",
	(format) => {
		const etf = {
			tsCode: "510300.SH",
			name: "沪深300ETF",
			side: "buy",
			price: 6.212,
			quantity: 9000,
			priceIncrement: 0.001,
		} as const;
		for (const includeBom of [true, false]) {
			const line = formatOrderBasketCsv(format, [etf], { includeBom }).split("\n")[1]?.split(",") ?? [];
			const col = format === "qmt" || format === "ptrade" ? 3 : 4;
			expect(line[col]).toBe("6.212");
			expect(Number(line[col]) * Number(line[col - 1])).toBe(55908);
		}
		for (const invalid of [{ price: 6.2121 }, { priceIncrement: 0 }, { quantity: 9000.5 }]) {
			expect(() => formatOrderBasketCsv(format, [etf, { ...etf, ...invalid }])).toThrow(/第 2 行.*510300/);
		}
	},
);
