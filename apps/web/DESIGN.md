---
version: "2.0"
name: Ditto Graphite G
description: >
  Local-first A-share stock and ETF quantitative decision, paper-trading,
  and manual-account workstation built on the Graphite G (Mineral Blue x Neutral Gray)
  dark/light design system and 16-route Workstation v2 architecture.

colors:
  # ── L1 Neutral Primitives (Graphite G Dark cool slate) ──
  neutral:
    0:   "oklch(0.22354 0.01233 248.378)"
    25:  "oklch(0.24063 0.01211 248.33)"
    50:  "oklch(0.26114 0.01044 242.105)"
    75:  "oklch(0.27405 0.00801 240.149)"
    100: "oklch(0.31686 0.01444 244.092)"
    150: "oklch(0.35111 0.01499 240.352)"
    200: "oklch(0.37574 0.01874 235.937)"
    300: "oklch(0.44 0.02 236)"
    400: "oklch(0.48403 0.02252 236.155)"
    500: "oklch(0.64913 0.02019 237.946)"
    600: "oklch(0.72764 0.01442 226.637)"
    700: "oklch(0.785 0.011 224)"
    800: "oklch(0.82434 0.00979 222.078)"
    900: "oklch(0.94664 0.00507 228.82)"
    950: "oklch(0.98 0.003 228)"

  # ── L1 Brand Primitives — Graphite G Mineral Blue ──
  brand:
    300: "oklch(0.86567 0.04744 238.522)"
    400: "oklch(0.82 0.056 241)"
    500: "oklch(0.78081 0.06101 242.522)"   # Dark primary mineral blue
    600: "oklch(0.66 0.068 245)"
    700: "oklch(0.4729 0.08099 248.293)"    # Light primary deep mineral blue

  # ── L2 Semantic Surfaces (Flat, zero frosted glass blur) ──
  surface-dark:
    app:            "oklch(0.22354 0.01233 248.378)"
    strip:          "oklch(0.24063 0.01211 248.33)"
    panel-base:     "oklch(0.26114 0.01044 242.105)"
    panel-elevated: "oklch(0.27405 0.00801 240.149)"
    overlay:        "oklch(0.31686 0.01444 244.092)"
    modal:          "oklch(0.35111 0.01499 240.352)"
    muted:          "oklch(0.23166 0.01074 242.198)"
  surface-light:
    app:            "oklch(0.94724 0.00542 117.926)"
    strip:          "oklch(0.95955 0.00411 121.562)"
    panel-base:     "oklch(0.98427 0.00395 106.472)"
    panel-elevated: "oklch(0.9989 0.00525 106.494)"
    overlay:        "oklch(0.99945 0.00263 106.447)"
    modal:          "oklch(0.99945 0.00263 106.447)"
    muted:          "oklch(0.93391 0.00512 145.534)"

  # ── L2 Brand Accent & Contrast-Calibrated Foreground ──
  brand-accent-dark:
    accent:         "oklch(0.78081 0.06101 242.522)"
    accent-hover:   "oklch(0.86567 0.04744 238.522)"
    accent-fg:      "oklch(0.24907 0.03666 246.533)"  # >= 5.8:1 contrast on accent
  brand-accent-light:
    accent:         "oklch(0.4729 0.08099 248.293)"
    accent-hover:   "oklch(0.39296 0.06596 245.708)"
    accent-fg:      "oklch(0.98351 0.00408 121.559)"

  # ── L4 Four Physically Isolated Financial Color Scales ──
  financial-scales:
    market-cn-dark:
      up-fg:        "oklch(0.715 0.158 22)"
      down-fg:      "oklch(0.735 0.118 155.5)"
    market-cn-light:
      up-fg:        "oklch(0.485 0.165 22)"
      down-fg:      "oklch(0.455 0.115 154)"
    statistical-diverging-dark:
      neg-5:        "oklch(0.48 0.11 248)"            # Deep Blue (invariant to CN/Intl)
      zero:         "oklch(0.35111 0.01 240)"         # Neutral Gray
      pos-5:        "oklch(0.7 0.145 50)"             # Warm Amber/Orange
    account-identities-dark:
      model:        "oklch(0.78081 0.06101 242.522)"  # Mineral Blue
      paper:        "oklch(0.755 0.095 296)"          # Slate Purple
      manual:       "oklch(0.795 0.115 74)"           # Warm Amber
    account-identities-light:
      model:        "oklch(0.4729 0.08099 248.293)"
      paper:        "oklch(0.46 0.12 296)"
      manual:       "oklch(0.49 0.115 64)"

  # ── L6 Interaction (Solid Focus + 2% Selected Row) ──
  interaction:
    focus-ring:       "0 0 0 2px var(--border-focus)"
    selected-bg-dark: "oklch(0.78081 0.06101 242.522 / 0.02)"
    selected-bg-light: "oklch(0.4729 0.08099 248.293 / 0.02)"
    selected-rail:    "2px solid var(--brand-accent)"

typography:
  ui:
    fontFamily: Inter
    fallback: "Noto Sans SC Variable, Source Han Sans SC, PingFang SC, system-ui"
    scale-rem: [0.625, 0.6875, 0.75, 0.8125, 0.875, 1.0, 1.125, 1.25, 1.5]
    weights: [400, 500, 600]
    letterSpacing: { tight: "0", normal: "0.02em", heading: "0" }
  heading:
    fontFamily: "Geist Sans"
    fallback: Inter
  numeric:
    fontFamily: "JetBrains Mono"
    features: "tabular-nums slashed-zero"
  code:
    fontFamily: "Geist Mono"
    fallback: "JetBrains Mono"

shell:
  rail-width: 0px
  header-height: 48px
  subnav-height: 36px
  quick-chart-width: 45%
  detail-width: 340px
  drawer-width: 440px
  status-bar-height: 1.5rem

density:
  presets:
    dense:       { row-height: 34px, panel-padding: 8px,  section-gap: 8px  }
    compact:     { row-height: 36px, panel-padding: 12px, section-gap: 12px }
    comfortable: { row-height: 42px, panel-padding: 16px, section-gap: 16px }

motion:
  durations: { fast: 150ms, normal: 200ms }
  policy: "State-feedback transitions only; zero ambient/breathing/number-roll animations; honors prefers-reduced-motion."
---

## Overview

Ditto Workstation v2 uses the **Graphite G** design system (`src/styles/design-tokens/*.css` is the single CSS source of truth, exported to DTCG JSON via `pnpm run build:tokens:check`). See [PRODUCT.md](PRODUCT.md) for product scope and [Workstation UI/UX v2 Blueprint](../../docs/design/2026-12-10-ditto-workstation-ui-v2-blueprint.md) for architectural background.

- **Design Mode — Operate**: Built for fast judgment, dense tabular comparison, and continuous multi-hour keyboard work. Flat surfaces, `1px` crisp borders, monospaced tabular numbers, and stable coordinates replace decorative glassmorphism, radial glows, noise textures, and ambient animations.
- **Zero "AI-Slop" Rule**: `NoiseLayer`, `useAtmosphere`, `45s` `panel-breathe` animations, frosted-glass `backdrop-blur`, infinite pulse animations, and rainbow per-domain color overrides are permanently removed.
- **Color Space**: All tokens are authored in OKLCH (`oklch(...)`) for uniform perceptual contrast control. Never introduce raw hex, RGB, or HSL values.

## Graphite G Dark & Light Palette and WCAG 2.2 AA

Both themes are contrast-audited by `pnpm run audit:tokens:contrast` and verified across all 16 product routes by `@axe-core/playwright`:

| Surface / Role | Dark Default (`:root`) | Light (`[data-theme="light"]`) | Contrast / Usage Rule |
|---|---|---|---|
| Canvas (`--surface-app`) | `oklch(0.22354 0.01233 248.378)` | `oklch(0.94724 0.00542 117.926)` | Deepest flat page background |
| Strip (`--surface-strip`) | `oklch(0.24063 0.01211 248.33)` | `oklch(0.95955 0.00411 121.562)` | 48px header, 36px sub-nav, toolbars |
| Panel (`--surface-panel-base`) | `oklch(0.26114 0.01044 242.105)` | `oklch(0.98427 0.00395 106.472)` | Primary content container with `1px` `--border-subtle` |
| Primary Accent (`--brand-accent`) | `oklch(0.78081 0.06101 242.522)` | `oklch(0.4729 0.08099 248.293)` | Mineral Blue; reserved for primary CTA, active tab, selected row rail, and keyboard focus |
| Accent Foreground (`--brand-accent-fg`) | `oklch(0.24907 0.03666 246.533)` | `oklch(0.98351 0.00408 121.559)` | ≥ 5.8:1 on dark `--brand-accent` |
| Text Hierarchy | `--text-primary` / `--text-secondary` / `--text-tertiary` | Calibrated dark ink on warm gray | Body & explanatory copy must use `--text-secondary` or higher (≥ 4.5:1); never use sub-AA muted text for readable prose |
| Keyboard Focus (`--border-focus`) | Solid `2px` `--brand-accent` (`--focus-ring-shadow`) | Solid `2px` `--brand-accent` | ≥ 3:1 non-text contrast; semi-transparent focus halos are forbidden |
| Selected Table Row | `2%` mineral-blue tint + `2px` left rail | `2%` mineral-blue tint + `2px` left rail | Preserves ≥ 4.6:1 contrast for red/green market numbers inside selected rows |

## Four Physically Isolated Financial Color Scales

Color is business language and must never mix across semantic domains (`tokens-data-viz.css` & `tokens-domain.css`):

1. **Market Direction (`--market-up-fg` / `--market-down-fg`, `--chart-series-up/down`)**:
   - A-share default is red-up / green-down; `[data-market-region="intl"]` flips to green-up / red-down.
   - Restricted strictly to price returns, PnL, trade sides, industry heatmap returns, and monthly PnL calendar cells. Always dual-encoded with explicit `+`/`−` signs or directional symbols.
   - **External net cash flows (`DEPOSIT` / `WITHDRAWAL`) are performance-neutral and must never use market up/down colors.**
2. **Statistical Diverging (`--stat-neg-5..1` / `--stat-zero` / `--stat-pos-1..5`, `--stat-missing-stripe`)**:
   - Colorblind-safe Deep Blue ↔ Neutral Gray (`0`) ↔ Warm Amber/Orange, with diagonal stripe pattern for missing cells.
   - Used for monthly IC, macro Regime IC, 2D parameter plateau heatmaps, and factor correlation matrices. **Never flips when toggling CN/Intl market colors.**
3. **Account Identities (locked site-wide)**:
   - `Model` = Mineral Blue (`--chart-combo-model`), `Paper` = Slate Purple (`--chart-combo-paper`), `Manual` = Warm Amber (`--chart-combo-manual`).
   - Enforced consistently across `/portfolio/accounts`, `/portfolio/signals`, `/portfolio/review`, and equity comparison curves.
4. **Research Comparison Runs (`--chart-run-1..8`)**:
   - Ordered palette paired with distinct line styles (solid / dashed / dotted) and direct right-edge labels; benchmarks use neutral thin strokes (`--chart-series-neutral`).

**Weekly Review Plan Tri-State Semantics**:
- `Confirmed deviation`: explicit deviation badge with planned vs actual quantities and user rationale (expanded first by default).
- `Waiting as planned`: neutral steady-state badge showing the non-action rationale (**never** styled as red/yellow alert).
- `Unlinked record`: explicit missing-journal notice (never inferred as discipline deviation).

## Shell Architecture & 16-Route Information Architecture

The legacy `56px` left icon rail is retired (`--shell-rail-width: 0px`). Workstation v2 uses a horizontal two-tier header shell:

```text
┌──────────────────────────────────────────────────────────────────────────┐
│ Top Header (48px): Ditto │ 今日 · 市场 · 研究 · 组合 · 系统 │ ⌘K │ Clock │ Prefs │
├──────────────────────────────────────────────────────────────────────────┤
│ Persistent Domain Sub-Nav (36px) — shown on Markets/Research/Portfolio/System │
├──────────────────────────────────────────────┬───────────────────────────┤
│ Primary Workspace (min-h-0 flex-1 overflow-y-auto) │ Optional Linked Quick-Chart │
│                                              │ Split (45%, J/K + Space)  │
└──────────────────────────────────────────────┴───────────────────────────┘
```

- **Global Top Bar Utilities (all live, zero disabled placeholders)**:
  1. `⌘K` Command Palette (instant ticker/name/pinyin jump + actions + `?` shortcut sheet: `G T/M/F/S/B/P/R`, `J/K`, `Space`, `W`, `P`, `[`/`]`, `⌘Enter`).
  2. `QueryClock` Time-Travel & 4-Wave Health Capsule (`PRE_OPEN`/`POST_CLOSE` indicator + amber historical PIT banner when time-traveling + wave watermarks drill-down to `/system`).
  3. Workstation Preferences Menu (Dark/Light theme, CN/Intl market colors, 3 density presets, default Today account).
- **16 Authoritative Product Routes** (enforced by `apps/web/scripts/audit-route-coverage.mjs`, zero orphan routes):
  - **Today (1)**: `/`
  - **Markets (4)**: `/markets`, `/markets/screener`, `/markets/watchlist`, `/instruments/$id`
  - **Research (5)**: `/research/factors`, `/research/strategies`, `/research/strategies/$id`, `/research/backtests`, `/research/backtests/$id`
  - **Portfolio (4)**: `/portfolio/signals`, `/portfolio/accounts`, `/portfolio/review`, `/portfolio/risk`
  - **System (2)**: `/system`, `/system/settings`

## Typography

- **4-Role Font System**: `Inter` + CJK (`Noto Sans SC Variable`, `Source Han Sans SC`, `PingFang SC`) for UI prose; `Geist Sans` for headings; `JetBrains Mono` with `tabular-nums slashed-zero` right-aligned for every price, return, weight, and monetary figure; `Geist Mono` for DSL formulas and code.
- **Strict `rem` Scale**: Chinese body copy `13–14px` (`--font-size-13` / `--font-size-14`), table figures `12–13px`, primary Today / Review capital figures `24px` (`--font-size-24`). Negative tracking (`tracking-tight`) and arbitrary `text-[10px/13px/24px]` utilities are forbidden.

### Interaction States

- **Keyboard Focus & Selection**: Solid `2px` `--brand-accent` (`--focus-ring-shadow`, ≥ 3:1 non-text contrast; semi-transparent focus halos are forbidden). Selected rows combine `2%` mineral-blue tint with a `2px` left rail so up/down market numbers keep ≥ 4.6:1 contrast.
- **Three Density Presets** (`data-density`): `dense` (`34px` row / `8px` pad), `compact` (`36px` row / `12px` pad, default), `comfortable` (`42px` row / `16px` pad). Density adjustments must never clip signs, units, or risk explanations.
- **Motion Discipline**: Only `150–200ms` state-change feedback; zero rolling counters, zero breathing borders, full `prefers-reduced-motion` compliance.
- **State Hierarchy**: `stale`, `warning`, and `critical` are distinct semantic tiers (see [Interaction State Spec](design/specs/04_interaction_state_spec.md)). Operational freshness/warning text must keep ≥ 4.5:1 contrast (`--text-secondary` or stronger).

### Data Freshness

Freshness follows the source's publication cadence, the trading calendar, `QueryClock` (`as_of_date` + `PRE_OPEN`/`POST_CLOSE`), and the supported task. There is no universal seconds/minutes expiry rule for daily prices, financial statements, and macro releases.

| Meaning | Product expression |
|---------|--------------------|
| Backend connectivity | Actual connection/request state; unknown latency remains unknown |
| Market data coverage | Latest complete trading date, 4-wave watermark status, and affected instruments/fields |
| Publication timing | Observation period and latest publication date where relevant |
| Task availability | Eligible, partial, stale, or blocked for the requested use, with a reason and next action |
| Running work | Actual saved task/run state, independently of market freshness |

Show historical `QueryClock` as-of dates separately from service connectivity (with an explicit amber time-travel banner when browsing a past session). A closed market is not an empty dataset; a frozen historical result does not become stale merely because newer prices exist. A failed request must leave loading and expose its effect and recovery action. Essential numbers, dates, and reasons retain readable contrast; fading or color alone cannot communicate validity.

## Visualization, Table Stack & Engineering Boundaries

- **Single Time-Series Engine**: `ChartCockpit` on `Lightweight Charts 5.x` with fixed top-left monospaced Data Window, line-style + legend sync, `CockpitPriceZone` primitives (ICT FVG & trade MAE/MFE bands), `signal`/`swing_high`/`swing_low` markers, `useBarReplay` (`[`/`]` local keyboard capture without leaking future bars), and Apache 2.0 attribution (`NOTICE` + `/system/settings`).
- **Lightweight Semantic Visualizations**: `ExecutionAlphaWaterfall`, `BrinsonAttributionChart`, `MonthlyPnlCalendarHeatmap`, `MonthlyReturnMatrix`, `StatHeatmapGrid`, `PreTrade1RCalculator`, and `InstrumentAutocomplete` are built as pure React SVG / CSS Grid primitives under `src/components/`. `recharts`, `ag-grid-community`, `ag-grid-react`, and `@radix-ui/react-dialog` are permanently removed.
- **Cross-Zero Cash Chart Ban**: Never render `component / total_change` 100% stacked bars (which break on negative signs or zero net change). Weekly Review B uses signed component rows with the explicit identity `Opening + Net External Flow + Net PnL = Ending`.
- **Single Table Foundation**: All feature tables use `DittoTable` (sticky headers, sorting, `J/K` + `Space` linked quick-chart split, 4 built-in task column presets, right-aligned tabular numbers). Zero raw feature `<table>` tags remain.
- **Machine-Enforced Architecture Boundaries**:
  - `FEATURE_INLINE_STYLE_ALLOWLIST` is empty (`features/**/*.tsx` has zero `style={{`).
  - Zero horizontal imports between sibling `src/features/*` slices (`dependency-cruiser.config.mjs`); cross-feature workflows live in `src/workflows/`.
  - Anti-overengineering redlines: no GoldenLayout/free floating panes, no node-wiring DAG canvas, no freehand chart drawing toolbar, no full-market tick orderbook.

## Performance & Accessibility Budgets

| Gate | Budget | Verification |
|---|---|---|
| Initial Production JS Bundle | ≤ `300 KiB` gzip | `task web-build` (`scripts/check-build-budget.mjs`) |
| Web Vitals & Canvas Smoothness | LCP ≤ `2.5s`, INP ≤ `200ms`, CLS ≤ `0.1`, 60Hz frame p95 ≤ `33ms` | Local production build + Chromium trace |
| WCAG 2.2 AA & Route Coverage | 0 serious/critical `@axe-core/playwright` violations across all 16 routes in Dark + Light; 0 dead tokens; 0 orphan routes | `task web-static`, `task web-quality`, `task test-system` |
