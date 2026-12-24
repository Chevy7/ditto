import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import { playwright } from "@vitest/browser-playwright";
import { defineConfig } from "vitest/config";
import { WEB_COVERAGE_EXCLUDE, WEB_COVERAGE_INCLUDE } from "./vitest-coverage-scope.mjs";

const coverageMode = process.argv.includes("--coverage");
const shardedMode = process.argv.some((arg) => arg === "--shard" || arg.startsWith("--shard="));

// Pure logic / model / formatter / contract-type tests that require neither jsdom
// nor MSW. Used as `unit-node` include AND `unit` exclude so `unit ∪ unit-node`
// forms a guaranteed exact partition of all unit test files with zero drops.
export const UNIT_NODE_TESTS = [
	"src/**/*.type-test.ts",
	"src/api/bootstrap.test.ts",
	"src/api/build-metadata.test.ts",
	"src/api/compatibility.test.ts",
	"src/api/long-task.test.ts",
	"src/api/transport-boundaries.test.ts",
	"src/api/transport.test.ts",
	"src/api/validation.test.ts",
	"src/components/chart/cockpit/chart-data.test.ts",
	"src/components/chart/cockpit/intraday-primitives.test.ts",
	"src/components/data/vis-primitives/scales-and-focus.test.ts",
	"src/entities/*/model/**/*.test.ts",
	"src/features/**/lib/**/*.test.ts",
	"src/features/**/model/**/*.test.ts",
	"src/features/**/queries/**/*.test.ts",
	"src/features/backtest/api/backtests.test.ts",
	"src/features/backtest/api/research-judgments.test.ts",
	"src/features/markets/components/market-view-contracts.test.ts",
	"src/features/portfolio/api/__tests__/account-reviews.test.ts",
	"src/features/portfolio/api/__tests__/account-runtime-boundaries.test.ts",
	"src/features/portfolio/api/__tests__/history-comparison.test.ts",
	"src/features/portfolio/api/__tests__/manual-history.test.ts",
	"src/features/portfolio/api/__tests__/model-history.test.ts",
	"src/features/portfolio/api/__tests__/paper-history.test.ts",
	"src/features/portfolio/api/__tests__/portfolio-comparison.test.ts",
	"src/features/portfolio/api/benchmark-fallback-label.test.ts",
	"src/features/portfolio/api/query-keys.test.ts",
	"src/features/research/api/__tests__/universes.test.ts",
	"src/features/shell/design-system-compliance.test.ts",
	"src/lib/api-error-text.test.ts",
	"src/lib/dsl-lexicon.test.ts",
	"src/lib/format-market.test.ts",
	"src/lib/instrument-label.test.ts",
	"src/lib/iso-calendar-date.test.ts",
	"src/lib/oklch.test.ts",
	"src/lib/quant-decimal.test.ts",
	"src/lib/utils.test.ts",
	"src/routes/**/*.test.ts",
];

export default defineConfig({
	define: {
		__DITTO_WEB_BUILD_METADATA__: JSON.stringify({
			productVersion: "0.1.0",
			gitSha: "a".repeat(40),
			apiContractVersion: "v1",
			apiContractSha256: "b".repeat(64),
			compatibilityPolicy: {
				schema: "ditto.cohort-compatibility-policy",
				schemaVersion: 1,
				policySha256: "c".repeat(64),
				current: {
					productVersion: "0.1.0",
					gitSha: "a".repeat(40),
					apiContractVersion: "v1",
					apiContractSha256: "b".repeat(64),
				},
				previous: [],
			},
		}),
	},
	resolve: {
		alias: {
			"@": path.resolve(import.meta.dirname, "./src"),
		},
	},
	test: {
		// Instrumentation makes the interaction-heavy governance suites several
		// times slower. Keep ordinary unit feedback at Vitest's strict 5s default,
		// while giving the same assertions a bounded budget under coverage.
		testTimeout: coverageMode ? 30_000 : 5_000,
		projects: [
			{
				extends: true,
				test: {
					name: "unit-node",
					globals: true,
					environment: "node",
					retry: 0,
					setupFiles: ["./src/test/setup-base.ts"],
					include: UNIT_NODE_TESTS,
					exclude: ["src/**/*.browser.test.{ts,tsx}"],
				},
			},
			{
				extends: true,
				test: {
					name: "unit",
					globals: true,
					environment: "jsdom",
					retry: 0,
					setupFiles: ["./src/test/setup-dom.ts"],
					include: ["src/**/*.test.{ts,tsx}", "src/**/*.type-test.ts"],
					exclude: ["src/**/*.browser.test.{ts,tsx}", ...UNIT_NODE_TESTS],
				},
			},
			{
				extends: true,
				plugins: [tailwindcss()],
				test: {
					name: "browser-ui",
					globals: true,
					retry: 0,
					include: ["src/**/*.browser.test.{ts,tsx}"],
					browser: {
						enabled: true,
						headless: true,
						provider: playwright(),
						instances: [{ browser: "chromium" }],
					},
				},
			},
			{
				extends: true,
				test: {
					name: "scripts",
					globals: true,
					environment: "node",
					retry: 0,
					include: ["scripts/**/*.test.{ts,mjs}"],
				},
			},
		],
		coverage: {
			provider: "v8",
			include: WEB_COVERAGE_INCLUDE,
			exclude: WEB_COVERAGE_EXCLUDE,
			reporter: shardedMode ? [] : ["text", "json"],
			...(shardedMode
				? {}
				: {
						thresholds: {
							// A ratchet just under the measured level, so coverage cannot regress unnoticed.
							statements: 90,
							branches: 80,
							functions: 88,
							lines: 92,
							"src/api/**/*.{ts,tsx}": { branches: 90 },
							"src/entities/*/api/**/*.{ts,tsx}": { branches: 90 },
							"src/features/*/api.{ts,tsx}": { branches: 90 },
							"src/features/*/api/**/*.{ts,tsx}": { branches: 90 },
							"src/features/portfolio/api/paper-accounts.ts": { branches: 90 },
						},
					}),
		},
	},
});
