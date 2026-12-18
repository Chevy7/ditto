#!/usr/bin/env node
// ─────────────────────────────────────────────
// Ditto WCAG 2.2 AA 4-Way Contrast & PF-1 Hue Consistency Audit
// Audits all 4 combinations: mist+cn, mist+intl, carbon+cn, carbon+intl
// ─────────────────────────────────────────────

import {
	contrastRatio,
	emoji,
	extractTokensFromCss,
	formatRatio,
	parseColorValue,
	readAllTokenFiles,
	resolveColor,
	wcagLevel,
} from "./token-utils.mjs";

// ── Token pair definitions ──

const SURFACE_PATTERNS = [
	"surface-app",
	"surface-chrome",
	"surface-canvas",
	"surface-panel-base",
	"surface-panel-elevated",
	"surface-strip",
	"surface-overlay",
	"surface-modal",
	"surface-muted",
	"surface-well",
	"surface-elevated",
	"surface-frosted",
	"surface-frosted-subtle",
	"code-bg",
	"danger-subtle-bg",
];

const TEXT_PATTERNS = [
	"text-primary",
	"text-secondary",
	"text-tertiary",
	"text-quaternary",
	"text-disabled",
	"text-data-stale",
	"text-link",
	"text-link-hover",
	"text-error",
	"text-warning",
	"text-success",
	"code-text",
	"brand-signature-fg",
];

const TEXT_USAGE_TIERS = Object.freeze({
	"text-disabled": "decorative",
	"text-quaternary": "operational",
	"text-data-stale": "operational",
	"text-tertiary": "operational",
	"text-secondary": "operational",
	"market-flat-fg": "metadata",
	"execution-cancelled-fg": "metadata",
});

const USAGE_TIER_GATES = Object.freeze({
	decorative: {
		failBelow: null,
		warnBelow: null,
		requiresNonColorMarker: false,
	},
	metadata: {
		failBelow: 3,
		warnBelow: 4.5,
		requiresNonColorMarker: false,
	},
	operational: {
		failBelow: 4.5,
		warnBelow: null,
		requiresNonColorMarker: false,
	},
	"data-critical": {
		failBelow: 4.5,
		warnBelow: null,
		requiresNonColorMarker: true,
	},
	badge: {
		failBelow: 4.5,
		warnBelow: null,
		requiresNonColorMarker: false,
	},
	"ui-component": {
		failBelow: 3,
		warnBelow: 4.5,
		requiresNonColorMarker: false,
	},
});

const BG_PATTERNS = ["overlay-2", "overlay-3", "overlay-4", "overlay-6", "overlay-8", "overlay-10", "overlay-12"];

const DOMAIN_FG_PATTERNS = [
	"market-up-fg",
	"market-down-fg",
	"market-flat-fg",
	"market-strong-fg",
	"market-weak-fg",
	"status-warn-fg",
	"status-danger-fg",
	"status-ok-fg",
	"account-model-fg",
	"account-paper-fg",
	"account-manual-fg",
	"risk-low-fg",
	"risk-medium-fg",
	"risk-high-fg",
	"risk-critical-fg",
	"risk-near-limit-fg",
	"risk-breach-fg",
	"execution-pending-fg",
	"execution-partial-fg",
	"execution-filled-fg",
	"execution-rejected-fg",
	"execution-cancelled-fg",
	"system-healthy-fg",
	"system-degraded-fg",
	"system-stale-fg",
	"system-down-fg",
	"data-quality-fresh-fg",
	"data-quality-delayed-fg",
	"data-quality-missing-fg",
	"model-stable-fg",
	"model-degrading-fg",
	"model-drifting-fg",
	"model-invalid-fg",
	"status-led-healthy",
	"status-led-degraded",
	"status-led-warning",
	"status-led-critical",
	"status-led-live",
	"status-led-idle",
	"status-led-error",
	"status-led-info",
];
const DOMAIN_FG_SURFACES = ["surface-app", "surface-panel-base"];

// Soft & opaque badge/stamp/CTA combos (composited over surface-panel-base when alpha < 1).
const BADGE_COMBOS = [
	["action-primary-fg", "action-primary-bg"],
	["action-primary-fg", "action-primary-hover"],
	["brand-accent-fg", "brand-accent"],
	["brand-accent", "brand-accent-subtle"],
	["brand-accent-stamp-fg", "brand-accent-subtle"],
	["status-warn-fg", "status-warn-bg"],
	["status-danger-fg", "status-danger-bg"],
	["status-ok-fg", "status-ok-bg"],
	["account-model-fg", "account-model-bg"],
	["account-paper-fg", "account-paper-bg"],
	["account-manual-fg", "account-manual-bg"],
	["status-led-critical", "risk-critical-bg"],
	["status-led-warning", "risk-medium-bg"],
	["status-led-info", "execution-partial-bg"],
	["execution-filled-fg", "execution-filled-bg"],
	["system-healthy-fg", "system-healthy-bg"],
	["risk-medium-fg", "risk-medium-bg"],
	["risk-critical-fg", "risk-critical-bg"],
	["market-up-fg", "market-up-bg"],
	["market-down-fg", "market-down-bg"],
	["market-up-fg", "market-up-stamp-bg"],
	["market-down-fg", "market-down-stamp-bg"],
];

// Selected-row contrast pairs (every text role inside a selected row MUST stay >= 4.5:1)
const SELECTED_ROW_FG_PATTERNS = [
	"text-primary",
	"text-secondary",
	"text-muted-on-selected",
	"market-up-sel-fg",
	"market-down-sel-fg",
];

// 7-step Market Heatmap pairs (Scale 1 — MUST flip bg & fg together on CN/Intl!)
const HEATMAP_STEPS = ["hm-p3", "hm-p2", "hm-p1", "hm-0", "hm-n1", "hm-n2", "hm-n3"];

// 9-step Statistical Diverging pairs (Scale 2 — NEVER flips on CN/Intl!)
const STAT_STEPS = ["st-n4", "st-n3", "st-n2", "st-n1", "st-0", "st-p1", "st-p2", "st-p3", "st-p4"];

const CHART_SERIES_PATTERNS = [
	"chart-axis-text",
	"chart-series-up",
	"chart-series-down",
	"chart-series-neutral",
	"chart-combo-model",
	"chart-combo-paper",
	"chart-combo-manual",
	"chart-run-1",
	"chart-run-2",
	"chart-run-3",
	"chart-run-4",
	"chart-run-5",
	"chart-run-6",
	"chart-run-7",
	"chart-run-8",
	"chart-quantile-1",
	"chart-quantile-2",
	"chart-quantile-3",
	"chart-quantile-4",
	"chart-quantile-5",
	"chart-ls-spread",
];
const CHART_SURFACE = "chart-bg";

// Non-text UI boundary check (>= 3:1 WCAG 1.4.11)
const FOCUS_RING_SURFACES = ["surface-app", "surface-panel-base"];

// ── Build token map (exact CSS cascade order) ──

export function extractBlocks(css, selector) {
	const stripped = css.replace(/\/\*[\s\S]*?\*\//g, "");
	const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
	// Anchor to line/block boundary so `[data-market-region="intl"]` never matches
	// compound `[data-theme="carbon"][data-market-region="intl"]`.
	const pattern = new RegExp(`(?:^|[}\\n])\\s*${escaped}\\s*\\{([^}]*)\\}`, "g");
	let combined = "";
	for (const match of stripped.matchAll(pattern)) {
		combined += `${match[1]}\n`;
	}
	return combined;
}

export function buildTokenMap(theme = "mist", region = "cn") {
	const files = readAllTokenFiles();
	let rootCss = "";
	let carbonCss = "";
	let intlCss = "";
	let carbonIntlCss = "";

	for (const { css } of files) {
		rootCss += extractBlocks(css, ":root");
		if (theme === "carbon") {
			carbonCss += extractBlocks(css, '[data-theme="carbon"]');
		}
		if (region === "intl") {
			intlCss += extractBlocks(css, '[data-market-region="intl"]');
		}
		if (theme === "carbon" && region === "intl") {
			carbonIntlCss += extractBlocks(css, '[data-theme="carbon"][data-market-region="intl"]');
		}
	}

	const tokens = extractTokensFromCss(rootCss + carbonCss + intlCss + carbonIntlCss);
	for (const [name, value] of Object.entries(tokens)) {
		tokens[`--${name}`] = value;
	}
	return tokens;
}

function resolveTokenValue(name, tokens) {
	return tokens[name] ?? tokens[name.replace(/^--/, "")] ?? tokens[`--${name}`];
}

function parseAuditVar(value) {
	const trimmed = value.trim();
	if (!trimmed.startsWith("var(") || !trimmed.endsWith(")")) return null;

	const inner = trimmed.slice(4, -1);
	let depth = 0;
	for (let i = 0; i < inner.length; i += 1) {
		const char = inner[i];
		if (char === "(") depth += 1;
		else if (char === ")") depth -= 1;
		else if (char === "," && depth === 0) {
			return {
				name: inner.slice(0, i).trim(),
				fallback: inner.slice(i + 1).trim(),
			};
		}
	}

	return {
		name: inner.trim(),
		fallback: null,
	};
}

export function resolveAuditColor(value, tokens, seen = new Set()) {
	if (seen.has(value)) return null;
	seen.add(value);

	const auditVar = parseAuditVar(value);
	if (auditVar) {
		const resolved = resolveTokenValue(auditVar.name, tokens);
		if (resolved) return resolveAuditColor(resolved, tokens, seen);
		return auditVar.fallback ? resolveAuditColor(auditVar.fallback, tokens, seen) : null;
	}

	const parsed = parseColorValue(value);
	if (parsed.type === "relative-oklch" && parsed.lMod === "l" && parsed.cMod === "c" && parsed.hMod === "h") {
		const base = resolveTokenValue(parsed.baseVar, tokens);
		if (!base) return null;
		const baseColor = resolveAuditColor(base, tokens, seen);
		if (!baseColor) return null;
		return {
			...baseColor,
			alpha: parsed.alpha,
			isDerived: true,
		};
	}

	return parsed.type === "oklch" ? resolveColor(value, tokens) : null;
}

function getTextUsageTier(textName) {
	if (TEXT_USAGE_TIERS[textName]) return TEXT_USAGE_TIERS[textName];
	if (textName === "text-error" || textName === "text-warning" || textName === "text-success") {
		return "data-critical";
	}
	return "operational";
}

function classifyByTier(usageTier, ratio) {
	const gate = USAGE_TIER_GATES[usageTier];

	if (usageTier === "decorative") {
		return { usageTier, status: "report", pass: true, requiresNonColorMarker: gate.requiresNonColorMarker };
	}

	if (gate.warnBelow !== null) {
		if (ratio < gate.failBelow)
			return { usageTier, status: "fail", pass: false, requiresNonColorMarker: gate.requiresNonColorMarker };
		if (ratio < gate.warnBelow)
			return { usageTier, status: "warn", pass: true, requiresNonColorMarker: gate.requiresNonColorMarker };
		return { usageTier, status: "pass", pass: true, requiresNonColorMarker: gate.requiresNonColorMarker };
	}

	return {
		usageTier,
		status: ratio < gate.failBelow ? "fail" : "pass",
		pass: ratio >= gate.failBelow,
		requiresNonColorMarker: gate.requiresNonColorMarker,
	};
}

function classifyContrast(textName, ratio) {
	return classifyByTier(getTextUsageTier(textName), ratio);
}

function updateCounts(classification, counts) {
	if (classification.status === "fail") counts.fail += 1;
	else if (classification.status === "warn") counts.warn += 1;
	else if (classification.status === "report") counts.report += 1;
	else counts.pass += 1;
}

function addUnresolved(unresolved, token, role, reason) {
	if (unresolved.some((entry) => entry.token === token && entry.role === role && entry.reason === reason)) return;
	unresolved.push({ token, role, reason });
}

function compositeEffLuminance(bgColor, surfColor) {
	const alpha = bgColor.alpha;
	const effR = bgColor.rgb[0] * alpha + surfColor.rgb[0] * (1 - alpha);
	const effG = bgColor.rgb[1] * alpha + surfColor.rgb[1] * (1 - alpha);
	const effB = bgColor.rgb[2] * alpha + surfColor.rgb[2] * (1 - alpha);
	return (
		0.2126 * (effR <= 0.03928 ? effR / 12.92 : ((effR + 0.055) / 1.055) ** 2.4) +
		0.7152 * (effG <= 0.03928 ? effG / 12.92 : ((effG + 0.055) / 1.055) ** 2.4) +
		0.0722 * (effB <= 0.03928 ? effB / 12.92 : ((effB + 0.055) / 1.055) ** 2.4)
	);
}

function isVermilionHue(oklch) {
	return oklch.H >= 0 && oklch.H <= 45;
}

function isEmeraldHue(oklch) {
	return oklch.H >= 145 && oklch.H <= 185;
}

function auditDomainFgs(combos, results, counts, unresolved) {
	for (const { name: comboName, tokens } of combos) {
		for (const surfName of DOMAIN_FG_SURFACES) {
			const surfVal = tokens[surfName];
			const surfColor = surfVal ? resolveAuditColor(surfVal, tokens) : null;
			if (!surfColor) {
				addUnresolved(
					unresolved,
					surfName,
					`domain-fg surface (${comboName})`,
					surfVal ? `could not resolve ${surfVal}` : "missing from token map",
				);
				continue;
			}
			for (const fgName of DOMAIN_FG_PATTERNS) {
				const fgVal = tokens[fgName];
				if (!fgVal) {
					addUnresolved(
						unresolved,
						fgName,
						`domain-fg (${comboName})`,
						"token is declared for audit but missing from token map",
					);
					continue;
				}
				const fgColor = resolveAuditColor(fgVal, tokens);
				if (!fgColor) {
					addUnresolved(unresolved, fgName, `domain-fg (${comboName})`, `could not resolve ${fgVal}`);
					continue;
				}
				const ratio = contrastRatio(surfColor.luminance, fgColor.luminance);
				const classification = classifyContrast(fgName, ratio);
				updateCounts(classification, counts);
				results.push({
					surface: `${surfName} (${comboName})`,
					text: fgName,
					ratio,
					level: wcagLevel(ratio),
					...classification,
				});
			}
		}
	}
}

function auditBadgeCombos(combos, results, counts, unresolved) {
	for (const { name: comboName, tokens } of combos) {
		const surfVal = tokens["surface-panel-base"];
		const surfColor = surfVal ? resolveAuditColor(surfVal, tokens) : null;
		if (!surfColor) {
			addUnresolved(
				unresolved,
				"surface-panel-base",
				`badge base (${comboName})`,
				"badge composite base is missing or unresolvable",
			);
			continue;
		}
		for (const [fgName, bgName] of BADGE_COMBOS) {
			const fgVal = tokens[fgName];
			const bgVal = tokens[bgName];
			if (!fgVal || !bgVal) {
				addUnresolved(unresolved, `${fgName}/${bgName}`, `badge (${comboName})`, "combo token missing from token map");
				continue;
			}
			const fgColor = resolveAuditColor(fgVal, tokens);
			const bgColor = resolveAuditColor(bgVal, tokens);
			if (!fgColor || !bgColor) {
				addUnresolved(unresolved, `${fgName}/${bgName}`, `badge (${comboName})`, "combo color unresolvable");
				continue;
			}
			const ratio = contrastRatio(compositeEffLuminance(bgColor, surfColor), fgColor.luminance);
			const classification = classifyByTier("badge", ratio);
			updateCounts(classification, counts);
			results.push({
				surface: `${bgName} (on panel-base, ${comboName})`,
				text: fgName,
				ratio,
				level: wcagLevel(ratio),
				composited: true,
				...classification,
			});
		}
	}
}

function auditSelectedRows(combos, results, counts, unresolved) {
	for (const { name: comboName, tokens } of combos) {
		const selVal = tokens["interaction-selected-bg"];
		const panelVal = tokens["surface-panel-base"];
		const selColor = selVal ? resolveAuditColor(selVal, tokens) : null;
		const panelColor = panelVal ? resolveAuditColor(panelVal, tokens) : null;
		if (!selColor || !panelColor) {
			addUnresolved(
				unresolved,
				"interaction-selected-bg",
				`selected-row (${comboName})`,
				"selected surface or panel base missing/unresolvable",
			);
			continue;
		}
		const bgLum = selColor.alpha < 1 ? compositeEffLuminance(selColor, panelColor) : selColor.luminance;
		for (const fgName of SELECTED_ROW_FG_PATTERNS) {
			const fgVal = tokens[fgName];
			if (!fgVal) {
				addUnresolved(unresolved, fgName, `selected-row (${comboName})`, "missing from token map");
				continue;
			}
			const fgColor = resolveAuditColor(fgVal, tokens);
			if (!fgColor) {
				addUnresolved(unresolved, fgName, `selected-row (${comboName})`, `could not resolve ${fgVal}`);
				continue;
			}
			const ratio = contrastRatio(bgLum, fgColor.luminance);
			const classification = classifyByTier("operational", ratio);
			updateCounts(classification, counts);
			results.push({
				surface: `interaction-selected-bg (${comboName})`,
				text: fgName,
				ratio,
				level: wcagLevel(ratio),
				...classification,
			});
		}
	}
}

function auditHeatmapAndHueConsistency(combos, state) {
	const { results, counts, unresolved, hueViolations } = state;
	for (const { name: comboName, region, tokens } of combos) {
		const isCn = region === "cn";
		const expectedPositive = isCn ? isVermilionHue : isEmeraldHue;
		const expectedNegative = isCn ? isEmeraldHue : isVermilionHue;
		const expectedPosLabel = isCn ? "vermilion [0..45]" : "emerald [145..185]";
		const expectedNegLabel = isCn ? "emerald [145..185]" : "vermilion [0..45]";

		// Check market-up/down & stamp backgrounds flip consistently with region
		for (const [tokenName, checkFn, expectedLabel] of [
			["market-up-fg", expectedPositive, expectedPosLabel],
			["market-up-sel-fg", expectedPositive, expectedPosLabel],
			["market-up-stamp-bg", expectedPositive, expectedPosLabel],
			["market-down-fg", expectedNegative, expectedNegLabel],
			["market-down-sel-fg", expectedNegative, expectedNegLabel],
			["market-down-stamp-bg", expectedNegative, expectedNegLabel],
		]) {
			const raw = tokens[tokenName];
			const resolved = raw ? resolveAuditColor(raw, tokens) : null;
			if (!resolved) {
				addUnresolved(unresolved, tokenName, `market-hue (${comboName})`, "missing or unresolvable");
				continue;
			}
			if (resolved.oklch.C > 0.01 && !checkFn(resolved.oklch)) {
				hueViolations.push(
					`[${comboName}] ${tokenName}: hue ${resolved.oklch.H.toFixed(1)}° violates ${expectedLabel} (PF-1)`,
				);
			}
		}

		for (const step of HEATMAP_STEPS) {
			const fgName = `${step}-fg`;
			const bgVal = tokens[step];
			const fgVal = tokens[fgName];
			if (!bgVal || !fgVal) {
				addUnresolved(unresolved, `${step}/${fgName}`, `heatmap (${comboName})`, "missing from token map");
				continue;
			}
			const bgColor = resolveAuditColor(bgVal, tokens);
			const fgColor = resolveAuditColor(fgVal, tokens);
			if (!bgColor || !fgColor) {
				addUnresolved(unresolved, `${step}/${fgName}`, `heatmap (${comboName})`, "could not resolve oklch");
				continue;
			}
			const ratio = contrastRatio(bgColor.luminance, fgColor.luminance);
			const classification = classifyByTier("data-critical", ratio);
			updateCounts(classification, counts);
			results.push({
				surface: `${step} (${comboName})`,
				text: fgName,
				ratio,
				level: wcagLevel(ratio),
				...classification,
			});

			// PF-1 Hue Consistency Check on positive/negative heatmap cells & their chromatic foregrounds
			if (step.startsWith("hm-p")) {
				if (bgColor.oklch.C > 0.01 && !expectedPositive(bgColor.oklch)) {
					hueViolations.push(
						`[${comboName}] ${step} bg hue ${bgColor.oklch.H.toFixed(1)}° violates ${expectedPosLabel} (PF-1)`,
					);
				}
				if (fgColor.oklch.C > 0.01 && !expectedPositive(fgColor.oklch)) {
					hueViolations.push(
						`[${comboName}] ${fgName} fg hue ${fgColor.oklch.H.toFixed(1)}° mismatches ${step} (${expectedPosLabel}) (PF-1)`,
					);
				}
			} else if (step.startsWith("hm-n")) {
				if (bgColor.oklch.C > 0.01 && !expectedNegative(bgColor.oklch)) {
					hueViolations.push(
						`[${comboName}] ${step} bg hue ${bgColor.oklch.H.toFixed(1)}° violates ${expectedNegLabel} (PF-1)`,
					);
				}
				if (fgColor.oklch.C > 0.01 && !expectedNegative(fgColor.oklch)) {
					hueViolations.push(
						`[${comboName}] ${fgName} fg hue ${fgColor.oklch.H.toFixed(1)}° mismatches ${step} (${expectedNegLabel}) (PF-1)`,
					);
				}
			}
		}
	}
}

function auditStatScaleAndInvariance(combos, state) {
	const { results, counts, unresolved, hueViolations } = state;
	const byThemeRegion = new Map(combos.map((c) => [`${c.theme}:${c.region}`, c.tokens]));
	for (const { name: comboName, tokens } of combos) {
		for (const step of STAT_STEPS) {
			const fgName = `${step}-fg`;
			const bgVal = tokens[step];
			const fgVal = tokens[fgName];
			if (!bgVal || !fgVal) {
				addUnresolved(unresolved, `${step}/${fgName}`, `stat-scale (${comboName})`, "missing from token map");
				continue;
			}
			const bgColor = resolveAuditColor(bgVal, tokens);
			const fgColor = resolveAuditColor(fgVal, tokens);
			if (!bgColor || !fgColor) {
				addUnresolved(unresolved, `${step}/${fgName}`, `stat-scale (${comboName})`, "could not resolve oklch");
				continue;
			}
			const ratio = contrastRatio(bgColor.luminance, fgColor.luminance);
			const classification = classifyByTier("data-critical", ratio);
			updateCounts(classification, counts);
			results.push({
				surface: `${step} (${comboName})`,
				text: fgName,
				ratio,
				level: wcagLevel(ratio),
				...classification,
			});
		}
	}

	// Verify Scale 2 statistical ramp NEVER flips between CN and Intl
	for (const theme of ["mist", "carbon"]) {
		const cnTokens = byThemeRegion.get(`${theme}:cn`);
		const intlTokens = byThemeRegion.get(`${theme}:intl`);
		if (!cnTokens || !intlTokens) continue;
		for (const step of STAT_STEPS) {
			for (const key of [step, `${step}-fg`]) {
				if (cnTokens[key] !== intlTokens[key]) {
					hueViolations.push(
						`[${theme}] Statistical scale token --${key} mutated between CN (${cnTokens[key]}) and Intl (${intlTokens[key]})`,
					);
				}
			}
		}
	}
}

function auditChartSeries(combos, results, counts, unresolved) {
	for (const { name: comboName, tokens } of combos) {
		const surfVal = tokens[CHART_SURFACE];
		if (!surfVal) {
			addUnresolved(
				unresolved,
				CHART_SURFACE,
				`chart-surface (${comboName})`,
				"token is declared for audit but missing from token map",
			);
			continue;
		}
		const surfColor = resolveAuditColor(surfVal, tokens);
		if (!surfColor) {
			addUnresolved(unresolved, CHART_SURFACE, `chart-surface (${comboName})`, `could not resolve ${surfVal}`);
			continue;
		}
		for (const seriesName of CHART_SERIES_PATTERNS) {
			const seriesVal = tokens[seriesName];
			if (!seriesVal) {
				addUnresolved(
					unresolved,
					seriesName,
					`chart-series (${comboName})`,
					"token is declared for audit but missing from token map",
				);
				continue;
			}
			const seriesColor = resolveAuditColor(seriesVal, tokens);
			if (!seriesColor) {
				addUnresolved(unresolved, seriesName, `chart-series (${comboName})`, `could not resolve ${seriesVal}`);
				continue;
			}
			const ratio = contrastRatio(surfColor.luminance, seriesColor.luminance);
			const level = wcagLevel(ratio);
			const classification = {
				usageTier: "data-critical",
				status: ratio < USAGE_TIER_GATES["data-critical"].failBelow ? "fail" : "pass",
				pass: ratio >= USAGE_TIER_GATES["data-critical"].failBelow,
				requiresNonColorMarker: true,
			};
			updateCounts(classification, counts);
			results.push({
				surface: `${CHART_SURFACE} (${comboName})`,
				text: seriesName,
				ratio,
				level,
				...classification,
			});
		}
	}
}

function auditFocusRing(baseThemes, results, counts, unresolved) {
	for (const { name: themeName, tokens } of baseThemes) {
		const focusVal = tokens["border-focus"];
		const focusColor = focusVal ? resolveAuditColor(focusVal, tokens) : null;
		if (!focusColor) {
			addUnresolved(unresolved, "border-focus", `focus-ring (${themeName})`, "missing or unresolvable");
			continue;
		}
		for (const surfName of FOCUS_RING_SURFACES) {
			const surfVal = tokens[surfName];
			const surfColor = surfVal ? resolveAuditColor(surfVal, tokens) : null;
			if (!surfColor) continue;
			const ratio = contrastRatio(surfColor.luminance, focusColor.luminance);
			const classification = classifyByTier("ui-component", ratio);
			updateCounts(classification, counts);
			results.push({
				surface: `${surfName} (${themeName})`,
				text: "border-focus",
				ratio,
				level: wcagLevel(ratio),
				...classification,
			});
		}
	}
}

export function runContrastAudit() {
	const combos = [
		{ name: "mist+cn", theme: "mist", region: "cn", tokens: buildTokenMap("mist", "cn") },
		{ name: "mist+intl", theme: "mist", region: "intl", tokens: buildTokenMap("mist", "intl") },
		{ name: "carbon+cn", theme: "carbon", region: "cn", tokens: buildTokenMap("carbon", "cn") },
		{ name: "carbon+intl", theme: "carbon", region: "intl", tokens: buildTokenMap("carbon", "intl") },
	];
	const baseThemes = [combos[0], combos[2]];

	const results = [];
	const counts = { pass: 0, fail: 0, warn: 0, report: 0 };
	const unresolved = [];
	const skipped = [];
	const hueViolations = [];

	// Surface × Text pairs in Mist and Carbon
	for (const { name: themeName, tokens: themeTokens } of baseThemes) {
		for (const surfName of SURFACE_PATTERNS) {
			for (const textName of TEXT_PATTERNS) {
				const surfVal = themeTokens[surfName];
				const textVal = themeTokens[textName];
				if (!surfVal) {
					addUnresolved(unresolved, surfName, `surface (${themeName})`, "missing from token map");
					continue;
				}
				if (!textVal) {
					addUnresolved(unresolved, textName, `text (${themeName})`, "missing from token map");
					continue;
				}
				const surfColor = resolveAuditColor(surfVal, themeTokens);
				const textColor = resolveAuditColor(textVal, themeTokens);
				if (!surfColor) {
					addUnresolved(unresolved, surfName, `surface (${themeName})`, `could not resolve ${surfVal}`);
					continue;
				}
				if (!textColor) {
					addUnresolved(unresolved, textName, `text (${themeName})`, `could not resolve ${textVal}`);
					continue;
				}
				if (surfColor.alpha < 0.5) {
					if (!skipped.some((entry) => entry.token === surfName)) {
						skipped.push({
							token: surfName,
							reason: `near-transparent background alpha ${surfColor.alpha.toFixed(2)}`,
						});
					}
					continue;
				}
				const ratio = contrastRatio(surfColor.luminance, textColor.luminance);
				const level = wcagLevel(ratio);
				const classification = classifyContrast(textName, ratio);
				updateCounts(classification, counts);
				results.push({
					surface: `${surfName} (${themeName})`,
					text: textName,
					ratio,
					level,
					...classification,
				});
			}
		}

		// Semi-transparent overlay × Text pairs on surface-panel-base
		for (const bgName of BG_PATTERNS) {
			for (const textName of ["text-primary", "text-secondary", "text-tertiary"]) {
				const bgVal = themeTokens[bgName];
				const textVal = themeTokens[textName];
				const surfVal = themeTokens["surface-panel-base"];
				if (!bgVal || !textVal || !surfVal) {
					addUnresolved(unresolved, bgName, `overlay (${themeName})`, "missing from token map");
					continue;
				}
				const bgColor = resolveAuditColor(bgVal, themeTokens);
				const textColor = resolveAuditColor(textVal, themeTokens);
				const surfColor = resolveAuditColor(surfVal, themeTokens);
				if (!bgColor || !textColor || !surfColor) {
					addUnresolved(unresolved, bgName, `overlay (${themeName})`, "could not resolve color");
					continue;
				}
				const effLum = compositeEffLuminance(bgColor, surfColor);
				const ratio = contrastRatio(effLum, textColor.luminance);
				const level = wcagLevel(ratio);
				const classification = classifyContrast(textName, ratio);
				updateCounts(classification, counts);
				results.push({
					surface: `${bgName} (on panel-base, ${themeName})`,
					text: textName,
					ratio,
					level,
					composited: true,
					...classification,
				});
			}
		}
	}

	auditFocusRing(baseThemes, results, counts, unresolved);
	auditSelectedRows(combos, results, counts, unresolved);
	auditChartSeries(combos, results, counts, unresolved);
	auditDomainFgs(combos, results, counts, unresolved);
	auditBadgeCombos(combos, results, counts, unresolved);
	const auditState = { results, counts, unresolved, hueViolations };
	auditHeatmapAndHueConsistency(combos, auditState);
	auditStatScaleAndInvariance(combos, auditState);

	return { results, counts, unresolved, skipped, hueViolations };
}

function main() {
	const { results, counts, unresolved, skipped, hueViolations } = runContrastAudit();

	const statusOrder = { fail: 0, warn: 1, report: 2, pass: 3 };
	results.sort((a, b) => {
		if (a.status !== b.status) return statusOrder[a.status] - statusOrder[b.status];
		return a.ratio - b.ratio;
	});

	console.log("\n## WCAG 2.2 AA 4-Way Contrast Audit — Mist/Carbon × CN/Intl\n");
	console.log(`Pairs checked: ${results.length}`);
	console.log(
		`${emoji(7)} Pass: ${counts.pass}  ${emoji(3)} Warn: ${counts.warn}  ${emoji(1)} Failed pairs: ${counts.fail}  Unresolved: ${unresolved.length}  Hue violations: ${hueViolations.length}  Report: ${counts.report}\n`,
	);

	if (hueViolations.length > 0) {
		console.log("### PF-1 Hue Consistency / Scale Isolation Violations\n");
		for (const violation of hueViolations) {
			console.log(`  - ${violation}`);
		}
		console.log("");
	}

	if (unresolved.length > 0) {
		console.log("### Unresolved Audit Tokens\n");
		console.log("| Token | Role | Reason |");
		console.log("|-------|------|--------|");
		for (const entry of unresolved) {
			console.log(`| ${entry.token} | ${entry.role} | ${entry.reason} |`);
		}
		console.log("");
	}

	if (counts.fail > 0) {
		console.log("### Failed Pairs\n");
		console.log("| Surface | Text | Usage | Ratio | Level |");
		console.log("|---------|------|-------|-------|-------|");
		for (const r of results.filter((r) => r.status === "fail")) {
			console.log(
				`| ${r.surface} | ${r.text} | ${r.usageTier} | ${formatRatio(r.ratio)} | ${emoji(r.ratio)} ${r.level} |`,
			);
		}
		console.log("");
	}

	if (skipped.length > 0) {
		console.log("### Excluded Transparent Backgrounds\n");
		console.log("| Token | Reason |");
		console.log("|-------|--------|");
		for (const entry of skipped) {
			console.log(`| ${entry.token} | ${entry.reason} |`);
		}
		console.log("");
	}

	if (counts.warn > 0) {
		console.log("### Warnings (below 4.5:1)\n");
		console.log("| Surface | Text | Usage | Ratio | Level |");
		console.log("|---------|------|-------|-------|-------|");
		for (const r of results.filter((r) => r.status === "warn")) {
			console.log(
				`| ${r.surface} | ${r.text} | ${r.usageTier} | ${formatRatio(r.ratio)} | ${emoji(r.ratio)} ${r.level} |`,
			);
		}
		console.log("");
	}

	const passing = results.filter((r) => r.status === "pass" && r.level !== "AAA");
	if (passing.length > 0) {
		console.log("### Weakest Passing Pairs\n");
		console.log("| Surface | Text | Usage | Ratio | Level |");
		console.log("|---------|------|-------|-------|-------|");
		for (const r of passing.slice(0, 10)) {
			console.log(
				`| ${r.surface} | ${r.text} | ${r.usageTier} | ${formatRatio(r.ratio)} | ${emoji(r.ratio)} ${r.level} |`,
			);
		}
		console.log("");
	}

	const totalFailures = counts.fail + unresolved.length + hueViolations.length;
	console.log(
		totalFailures === 0
			? "All 4-way gating pairs pass WCAG 2.2 AA and PF-1 hue consistency gates."
			: `${counts.fail} pair(s) fail contrast gates; ${unresolved.length} unresolved token(s); ${hueViolations.length} hue violation(s).`,
	);

	const reportOnly = process.argv.includes("--report-only");
	process.exit(!reportOnly && totalFailures > 0 ? 1 : 0);
}

const isDirectRun = process.argv[1] && import.meta.url === new URL(`file://${process.argv[1]}`).href;
if (isDirectRun) {
	main();
}
