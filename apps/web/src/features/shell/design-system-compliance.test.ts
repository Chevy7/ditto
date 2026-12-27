import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { basename, extname, join, relative } from "node:path";
import { describe, expect, it } from "vitest";

/* ------------------------------------------------------------------ */
/*  Helpers                                                            */
/* ------------------------------------------------------------------ */

const SRC_ROOT = join(import.meta.dirname, "../../");

const INLINE_STYLE_PATTERN = /style=\{\{/g;
const NEGATIVE_LETTER_SPACING_PATTERNS: readonly RegExp[] = [
	/letter-spacing\s*:\s*-/,
	/tracking-\[-/,
	/\btracking-tight\b/,
];

const FEATURE_INLINE_STYLE_ALLOWLIST = new Set<string>([]);

const COMPONENT_INLINE_STYLE_ALLOWLIST = new Set([
	"components/chart/cockpit/chart-cockpit.tsx",
	// 从 chart-cockpit 拆出的顶栏动态序列/指标读数色点（色值来自运行时序列 token）
	"components/chart/cockpit/cockpit-toolbar.tsx",
	// 序列色点：与 cockpit 同类的动态渲染原语（色值来自运行时序列 token）
	"components/chart/cockpit/chart-legend.tsx",
	// Today 定向零线贡献条宽度由运行时损益占比驱动
	"components/data/contribution-bar/contribution-bar.tsx",
	// DittoTable 长列表虚拟滚动占位高度由可视窗口驱动
	"components/data/ditto-table/ditto-table.tsx",
	// 申万行业热力图 Canvas 容器高度由布局参数驱动
	"components/data/treemap/industry-treemap.tsx",
	// 联动 K 线分屏宽度由拖拽状态驱动
	"components/shell/linked-quick-chart-split.tsx",
	// WorkspaceSplitLayout 左右列宽与三栏主从比例由布局参数驱动
	"components/layout/workspace-split-layout.tsx",
]);

function relativeSourcePath(filePath: string): string {
	return relative(SRC_ROOT, filePath);
}

function readAllFiles(dir: string, extensions: string[], exclude: string[] = []): Map<string, string> {
	const result = new Map<string, string>();

	function walk(current: string) {
		for (const entry of readdirSync(current)) {
			const full = join(current, entry);
			const stat = statSync(full);

			if (stat.isDirectory()) {
				if (exclude.some((ex) => full.includes(ex))) continue;
				walk(full);
			} else if (stat.isFile() && extensions.includes(extname(full)) && !exclude.some((ex) => full.includes(ex))) {
				result.set(full, readFileSync(full, "utf-8"));
			}
		}
	}

	walk(dir);
	return result;
}

/* ------------------------------------------------------------------ */
/*  1. Legacy token references                                         */
/* ------------------------------------------------------------------ */

describe("Legacy token compliance", () => {
	const LEGACY_TOKEN_MAP: Record<string, string> = {
		"--color-surface-hover": "--color-interaction-hover-subtle-bg",
		"--color-foreground-primary": "--color-foreground",
		"--color-status-success": "--color-system-healthy",
		"--color-status-error": "--color-system-down",
		"--color-status-warning": "--color-risk-warning",
		"--color-surface-base": "--color-surface-1",
		"--color-surface-elevated": "--color-surface-2",
		"--color-brand-primary": "--color-brand-500",
		"--color-brand-accent": "--color-accent",
		"--color-border-default": "--color-border",
	};

	const files = readAllFiles(join(SRC_ROOT, "features"), [".tsx", ".css"], ["node_modules", ".test."]);

	it("no legacy token references in feature source files", () => {
		const violations: string[] = [];

		for (const [filePath, content] of files) {
			const relPath = filePath.replace(SRC_ROOT, "");
			for (const [legacy] of Object.entries(LEGACY_TOKEN_MAP)) {
				// Match as CSS variable usage: var(--xxx) or direct reference
				const pattern = new RegExp(
					`var\\(${legacy.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\)|` +
						`${legacy.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?=\\s*[:;)])`,
					"g",
				);
				const matches = content.match(pattern);
				if (matches) {
					violations.push(`${relPath}: ${legacy} (${matches.length}x) → use ${LEGACY_TOKEN_MAP[legacy]}`);
				}
			}
		}

		expect(violations.join("\n"), `${violations.length} legacy token references found:\n`).toBe("");
	});

	it("all legacy token aliases are unreferenced in features", () => {
		const legacyNames = Object.keys(LEGACY_TOKEN_MAP);
		const totalRefs: string[] = [];

		for (const [filePath, content] of files) {
			const relPath = filePath.replace(SRC_ROOT, "");
			for (const legacy of legacyNames) {
				if (content.includes(legacy)) {
					totalRefs.push(relPath);
				}
			}
		}

		expect(totalRefs.length, `Total files still referencing legacy tokens: ${totalRefs.length}`).toBe(0);
	});
});

/* ------------------------------------------------------------------ */
/*  4. Inline style boundaries                                         */
/* ------------------------------------------------------------------ */

describe("Inline style compliance", () => {
	const featureFiles = readAllFiles(join(SRC_ROOT, "features"), [".tsx"], ["node_modules", ".test."]);

	const componentFiles = readAllFiles(join(SRC_ROOT, "components"), [".tsx"], ["node_modules", ".test."]);

	it("keeps inline-style allowlists free of deleted or nonexistent files", () => {
		const stale = [...FEATURE_INLINE_STYLE_ALLOWLIST, ...COMPONENT_INLINE_STYLE_ALLOWLIST].filter(
			(relPath) => !existsSync(join(SRC_ROOT, relPath)),
		);
		expect(stale).toEqual([]);
	});

	it("keeps feature source files free of local inline styles", () => {
		const violations: string[] = [];

		for (const [filePath, content] of featureFiles) {
			const relPath = relativeSourcePath(filePath);
			if (FEATURE_INLINE_STYLE_ALLOWLIST.has(relPath)) continue;

			const matches = content.match(INLINE_STYLE_PATTERN);
			if (matches) {
				violations.push(`${relPath}: style={{ (${matches.length}x)`);
			}
		}

		expect(violations.join("\n"), `${violations.length} feature files with inline styles:\n`).toBe("");
	});

	it("keeps shared inline styles constrained to dynamic rendering primitives", () => {
		const violations: string[] = [];

		for (const [filePath, content] of componentFiles) {
			const relPath = relativeSourcePath(filePath);
			if (COMPONENT_INLINE_STYLE_ALLOWLIST.has(relPath)) continue;

			const matches = content.match(INLINE_STYLE_PATTERN);
			if (matches) {
				violations.push(`${relPath}: style={{ (${matches.length}x)`);
			}
		}

		expect(violations.join("\n"), `${violations.length} component files with unapproved inline styles:\n`).toBe("");
	});
});

/* ------------------------------------------------------------------ */
/*  2. Arbitrary pixel font sizes                                      */
/* ------------------------------------------------------------------ */

describe("Typography compliance", () => {
	const files = readAllFiles(join(SRC_ROOT, "features"), [".tsx"], ["node_modules", ".test."]);
	const coreFiles = new Map([
		...readAllFiles(join(SRC_ROOT, "features"), [".tsx"], ["node_modules", ".test."]),
		...readAllFiles(join(SRC_ROOT, "components"), [".tsx"], ["node_modules", ".test."]),
		...readAllFiles(join(SRC_ROOT, "styles"), [".css"], ["node_modules", ".test."]),
	]);

	// 12px floor & integer-aligned rem typography scale (PF-3): ban sub-12px and half-px sizes
	const FORBIDDEN_FONT_SIZES: Record<string, string> = {
		"text-\\[10px\\]": "text-xs (12px floor)",
		"text-\\[11px\\]": "text-xs (12px floor)",
		"text-\\[12\\.5px\\]": "text-sm (13px / 0.8125rem)",
		"text-\\[13px\\]": "text-sm",
		"text-\\[13\\.5px\\]": "text-base (14px / 0.875rem)",
		"text-\\[14\\.5px\\]": "text-md (15px / 0.9375rem)",
		"text-\\[24px\\]": "text-3xl",
		"text-\\[var\\(--text-xs\\)\\]": "text-xs",
		"text-\\[var\\(--text-sm\\)\\]": "text-sm",
		"text-\\[var\\(--font-size-10\\)\\]": "text-xs (12px floor)",
		"text-\\[var\\(--font-size-11\\)\\]": "text-xs (12px floor)",
		"text-\\[var\\(--font-size-12\\)\\]": "text-meta",
	};

	it("no arbitrary pixel font sizes that should use semantic utilities", () => {
		const violations: string[] = [];

		for (const [filePath, content] of files) {
			const relPath = filePath.replace(SRC_ROOT, "");
			for (const [pattern, replacement] of Object.entries(FORBIDDEN_FONT_SIZES)) {
				const regex = new RegExp(pattern, "g");
				const matches = content.match(regex);
				if (matches) {
					violations.push(`${relPath}: ${matches[0]} → ${replacement} (${matches.length}x)`);
				}
			}
		}

		expect(violations.join("\n"), `${violations.length} arbitrary font-size usages found:\n`).toBe("");
	});

	it("keeps core shell and component typography free of negative letter spacing (except >=22px display classes in globals.css)", () => {
		const violations: string[] = [];
		const ALLOWED_DISPLAY_SELECTORS = new Set([".ditto-figure", ".ditto-figure-md", ".ditto-verdict"]);

		for (const [filePath, content] of coreFiles) {
			const relPath = relativeSourcePath(filePath);
			if (relPath === "styles/globals.css") {
				// Strip allowed >=22px optical display class blocks before scanning for negative letter-spacing
				const stripped = content.replace(/(\.ditto-(?:figure-md|figure|verdict))\s*\{[^{}]*\}/g, (match, selector) =>
					ALLOWED_DISPLAY_SELECTORS.has(selector) ? "" : match,
				);
				for (const pattern of NEGATIVE_LETTER_SPACING_PATTERNS) {
					if (pattern.test(stripped)) {
						violations.push(`${relPath}: ${pattern.source}`);
					}
				}
				continue;
			}
			for (const pattern of NEGATIVE_LETTER_SPACING_PATTERNS) {
				if (pattern.test(content)) {
					violations.push(`${relPath}: ${pattern.source}`);
				}
			}
		}

		expect(violations.join("\n"), `${violations.length} negative letter-spacing usages found:\n`).toBe("");
	});

	it("keeps all CSS stylesheets free of !important overrides (PF-2)", () => {
		const cssFiles = readAllFiles(join(SRC_ROOT, "styles"), [".css"], ["node_modules", ".test."]);
		const violations: string[] = [];

		for (const [filePath, content] of cssFiles) {
			const relPath = relativeSourcePath(filePath);
			const stripped = content.replace(/\/\*[\s\S]*?\*\//g, "");
			if (/!important\b/i.test(stripped)) {
				violations.push(`${relPath}: contains !important`);
			}
		}

		expect(violations.join("\n"), `${violations.length} CSS files with !important found:\n`).toBe("");
	});

	it("enforces 12px (0.75rem) typography floor in base tokens and globals.css (PF-3)", () => {
		const tokensBase = readFileSync(join(SRC_ROOT, "styles/design-tokens/tokens-base.css"), "utf-8");
		const globalsCss = readFileSync(join(SRC_ROOT, "styles/globals.css"), "utf-8");
		expect(tokensBase).not.toContain("--font-size-10:");
		expect(tokensBase).not.toContain("--font-size-11:");
		expect(tokensBase).toContain("--font-size-12: 0.75rem;");
		expect(globalsCss).toContain("--text-meta: var(--font-size-12);");
		expect(globalsCss).toContain("--text-xs: var(--font-size-13);");
		expect(globalsCss).toContain("--text-sm: var(--font-size-13-5);");
		expect(globalsCss).toMatch(/\.ditto-sec-title\s*\{[^}]*font-size: var\(--font-size-14-5\);/);
		const components = readFileSync(join(SRC_ROOT, "styles/design-tokens/tokens-component.css"), "utf-8");
		expect(components).toContain("--badge-font-size: var(--font-size-13);");
	});

	it("enforces >=12px font floor across all SVG, Canvas, and utility typography in features & components (PF-3)", () => {
		const allTsFiles = new Map([
			...readAllFiles(join(SRC_ROOT, "features"), [".ts", ".tsx"], ["node_modules", ".test."]),
			...readAllFiles(join(SRC_ROOT, "components"), [".ts", ".tsx"], ["node_modules", ".test."]),
		]);
		const sub12Patterns: readonly RegExp[] = [
			/\btext-\[(?:[6-9]|1[01])px\]/g,
			/\bfontSize\s*=\s*(?:\{\s*(?:[6-9]|1[01])\s*\}|"(?:[6-9]|1[01])(?:px)?")/g,
			/\.font\s*=\s*[^;\n]*\b(?:[6-9]|1[01])px\b/g,
		];
		const violations: string[] = [];
		for (const [filePath, content] of allTsFiles) {
			const relPath = relativeSourcePath(filePath);
			for (const pattern of sub12Patterns) {
				const matches = content.match(pattern);
				if (matches) {
					violations.push(`${relPath}: ${matches.join(", ")}`);
				}
			}
		}
		expect(violations.join("\n"), `${violations.length} sub-12px typography violations found:\n`).toBe("");
	});
});

/* ------------------------------------------------------------------ */
/*  3. Page-level spacing compliance                                   */
/* ------------------------------------------------------------------ */

describe("Page spacing compliance", () => {
	const pageFiles = readAllFiles(join(SRC_ROOT, "features"), [".tsx"], ["node_modules", ".test."]);

	// Only check files ending in *-page.tsx
	const pageEntries = [...pageFiles.entries()].filter(([path]) => basename(path).endsWith("-page.tsx"));

	it("page containers use density-responsive panel padding", () => {
		const violations: string[] = [];

		for (const [filePath, content] of pageEntries) {
			const relPath = filePath.replace(SRC_ROOT, "");
			// Raw p-4 or px-4 py-4 at the main container level should use token
			// Check for raw Tailwind padding in the main panel div
			if (content.match(/className="[^"]*\bp-[34]\b/) && !content.includes("density-panel-padding")) {
				violations.push(`${relPath}: uses raw p-3/p-4 instead of density-panel-padding`);
			}
		}

		expect(violations.join("\n"), `${violations.length} pages with raw padding:\n`).toBe("");
	});

	it("page grid gaps use density tokens, not raw gap-4", () => {
		const violations: string[] = [];

		for (const [filePath, content] of pageEntries) {
			const relPath = filePath.replace(SRC_ROOT, "");
			// gap-4 at the top-level grid should be a density token
			if (
				content.match(/className="[^"]*\bgap-4\b/) &&
				!content.includes("density-gutter") &&
				!content.includes("section-gap")
			) {
				violations.push(`${relPath}: uses raw gap-4 instead of density token`);
			}
		}

		expect(violations.join("\n"), `${violations.length} pages with raw gap-4:\n`).toBe("");
	});
});
