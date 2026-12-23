---
version: "15.0"
name: Ditto V15 Mist / Carbon
description: >
  Local-first A-share stock, ETF, and convertible bond quantitative decision,
  intraday microstructure, paper-trading, and manual-account workstation built on
  the 39-table Data Lake v2, V15 Mist (Glacier Silver) and Carbon (Pure Obsidian)
  OKLCH design system, 52px/44px/28px desktop shell, and 17 authoritative routes.

colors:
  # ── L1 Neutral Primitives — Mist (Glacier Silver Light Default) ──
  neutral:
    0:   "oklch(0.94241 0.00457 258.325)"
    25:  "oklch(0.96424 0.00414 271.369)"
    50:  "oklch(0.97295 0.00287 264.542)"
    75:  "oklch(0.99135 0.00132 286.376)"
    100: "oklch(0.96048 0.00455 258.325)"
    150: "oklch(0.92105 0.00751 260.732)"
    200: "oklch(0.84015 0.01415 258.349)"
    500: "oklch(0.48641 0.02516 259.182)"
    700: "oklch(0.33909 0.01942 260.657)"
    900: "oklch(0.2042 0.01287 264.235)"
    950: "oklch(0.18687 0.01068 268.112)"

  # ── L2 Semantic Surfaces (Flat, zero frosted glass blur) ──
  surface-mist:
    chrome:         "oklch(0.94241 0.00457 258.325)"
    canvas:         "oklch(0.97295 0.00287 264.542)"
    panel-base:     "oklch(0.99135 0.00132 286.376)"
    muted:          "oklch(0.96424 0.00414 271.369)"
  surface-carbon:
    chrome:         "oklch(0.15999 0.00418 285.918)"
    canvas:         "oklch(0.18309 0.00404 285.994)"
    panel-base:     "oklch(0.20593 0.00589 285.871)"

  # ── L2 Achromatic Primary CTA & Steel Blue Analysis Accent ──
  brand-mist:
    action-primary: "oklch(0.2042 0.01287 264.235)"
    brand-accent:   "oklch(0.43275 0.0762 246.584)"
  brand-carbon:
    action-primary: "oklch(0.955 0.003 286)"
    brand-accent:   "oklch(0.75 0.07 246)"

  # ── L4 Four Physically Isolated Financial Color Scales ──
  financial-scales:
    market-cn-mist:
      up-fg:        "oklch(0.50188 0.17758 27.044)"
      down-fg:      "oklch(0.471 0.09142 165.92)"
    statistical-diverging:
      invariant:    "Steel Blue ↔ Neutral Gray ↔ Ochre (never flips with CN/Intl)"
    account-identities:
      model:        "Steel Blue (--account-model-fg / --chart-combo-model)"
      paper:        "Slate Purple (--account-paper-fg / --chart-combo-paper)"
      manual:       "Burnished Copper H=42° (--account-manual-fg / --chart-combo-manual, separated from Warning Amber)"

  # ── L6 Interaction (High-Contrast Solid Focus & Selected Row Contrast Preservation) ──
  interaction:
    focus-ring:     "0 0 0 2px var(--border-focus)"
    selected-row:   "data-row-selected='true' with --text-muted-on-selected & --market-up/down-sel-fg >= 4.5:1"

typography:
  ui:
    fontFamily: "Inter"
    fallback: "Noto Sans SC, Source Han Sans SC, PingFang SC, Hiragino Sans GB, system-ui"
    floor-px: 12
    scale-rem: [0.75, 0.8125, 0.875, 0.9375, 1.0, 1.125, 1.25, 1.5, 2.125]
    weights: [400, 500, 600]
    letterSpacing: { tight: "0", normal: "0.02em", heading: "0" }
  heading:
    fontFamily: "Geist Sans"
    fallback: "Inter"
  numeric:
    fontFamily: "Geist Mono"
    fallback: "JetBrains Mono, ui-monospace"
    features: "tabular-nums slashed-zero"
  code:
    fontFamily: "Geist Mono"
    fallback: "JetBrains Mono, ui-monospace"

shell:
  rail-width: 52px
  topbar-height: 44px
  status-bar-height: 28px
  quick-chart-width: 45%
  detail-width: 348px
  drawer-width: 440px

density:
  presets:
    ultra-compact: { row-height: 28px, visible-rows-220px: 8 }
    compact:       { row-height: 35px, visible-rows-220px: 6 }
    standard:      { row-height: 42px, visible-rows-220px: 5 }
    relaxed:       { row-height: 50px, visible-rows-220px: 4 }

motion:
  durations: { fast: 150ms, detent: 190ms, normal: 200ms }
  policy: "State-feedback transitions only; zero ambient/breathing/number-roll animations; honors prefers-reduced-motion."
---

## Overview

Ditto Workstation V15 uses the **Mist / Carbon** OKLCH design system (`src/styles/design-tokens/*.css` is the single CSS source of truth across 8 layers and 493 tokens, exported to DTCG JSON via `pnpm run build:tokens:check` and audited across 1,020+ four-way contrast pairs via `pnpm run audit:tokens:contrast`). See [PRODUCT.md](PRODUCT.md) for product scope.

- **Design Mode — Operate**: Built for high-speed financial judgment, dense tabular comparison, intraday microstructure inspection, and continuous multi-hour keyboard work. Crisp `1px` hairline borders, `2/3/4px` precision corners, monospaced tabular numbers with `.num-currency` / `.num-decimal` de-emphasis, and stable coordinates replace decorative glassmorphism, radial glows, noise textures, and ambient animations.
- **Zero "AI-Slop" Rule**: `NoiseLayer`, `useAtmosphere`, `panel-breathe`, frosted-glass `backdrop-blur`, infinite pulse animations, and rainbow per-domain overrides are permanently banned.
- **Pure OKLCH Color Space**: All tokens are authored in OKLCH (`oklch(...)`) for uniform perceptual contrast control. Raw hex, RGB, or HSL literals outside `src/styles/design-tokens/*.css` and `src/lib/oklch.ts` fail CI (`tooling/quality/frontend_gates.mjs`).

## V15 Mist (Light Default) & Carbon (Dark) Palette and 4-Way WCAG 2.2 AA

Both themes paired with both market-color polarities (`mist+cn`, `mist+intl`, `carbon+cn`, `carbon+intl`) are contrast-audited statically (1,020+ token pairs) and verified in Chromium by `@axe-core/playwright`:

| Surface / Role | Mist Default (`:root`) | Carbon (`[data-theme="carbon"]`) | Contrast / Usage Rule |
|---|---|---|---|
| Chrome (`--surface-chrome`) | `oklch(0.94241 0.00457 258.325)` | `oklch(0.15999 0.00418 285.918)` | 52px left rail, 44px top sub-bar, 28px status bar |
| Canvas (`--surface-canvas`) | `oklch(0.97295 0.00287 264.542)` | `oklch(0.18309 0.00404 285.994)` | Recessed strips, table headers, subtle wells |
| Panel (`--surface-panel-base`) | `oklch(0.99135 0.00132 286.376)` | `oklch(0.20593 0.00589 285.871)` | Primary work surface with `1px` `--border-subtle` |
| Primary CTA (`--action-primary-bg`) | Achromatic charcoal (`L≈0.204`) | Achromatic off-white (`L≈0.955`) | Non-chromatic primary action keeps financial colors unpolluted |
| Analysis Accent (`--brand-accent`) | Steel Blue (`oklch(0.43275 0.0762 246.584)`) | Calibrated Steel Blue | Reserved for analysis references, plans, and links |
| Keyboard Focus (`--border-focus`) | Solid `2px` high-contrast outline (`≥ 13.9:1`) | Solid `2px` high-contrast outline | Semi-transparent focus halos are forbidden |
| Selected Table Row | `data-row-selected="true"` | Dedicated `--text-muted-on-selected` & `--market-up/down-sel-fg` | Preserves `≥ 4.5:1` contrast for all text and directional PnL inside selected rows |

## Four Physically Isolated Financial Color Scales

Color is business language and must never mix across semantic domains (`tokens-data-viz.css` & `tokens-domain.css`):

1. **Market Direction (`--market-up-fg` / `--market-down-fg`, `--hm-n3..p3`)**:
   - A-share default (`data-market-region="cn"`) is Vermilion red-up / Emerald green-down; `[data-market-region="intl"]` flips both text and heatmap cells in lockstep.
   - Restricted strictly to price returns, PnL, trade sides, industry heatmap returns, and monthly PnL calendar cells. Always dual-encoded with explicit `+`/`−` signs or `▲`/`▼` glyphs.
   - **External net cash flows (`DEPOSIT` / `WITHDRAWAL`) are performance-neutral and never use market up/down colors.**
2. **Statistical Diverging (`--st-n4..p4`, `--stat-missing-stripe`)**:
   - Colorblind-safe Steel Blue ↔ Neutral Gray (`0`) ↔ Ochre, with diagonal stripes for missing cells.
   - Used for IC/IR heatmaps, macro Regime IC, 2D parameter plateau heatmaps, and correlation matrices. **Never flips when toggling CN/Intl.**
3. **Account Identities (locked site-wide)**:
   - `Model` = Steel Blue (`--account-model-fg`), `Paper` = Slate Purple (`--account-paper-fg`), `Manual` = Burnished Brass (`--account-manual-fg`).
4. **Research Comparison Runs (`--chart-run-1..8`)**:
   - Ordered palette paired with distinct line styles (solid / dashed / dotted) and direct right-edge labels; benchmarks use neutral thin strokes.

**Tri-State Decision Grammar**:
- `○` Original plan (`--brand-accent`) · `◇` Live calculation (`--status-warn-fg`) · `●` Executed fact (`--text-primary`).
- Weekly Review plans distinguish `Confirmed deviation` (expanded first), `Waiting as planned` (neutral steady styling — never red/yellow alert), and `Unlinked record`.

## V15 Desktop Shell Architecture & 17-Route Information Architecture

```text
┌────┬───────────────────────────────────────────────────────────────────────┐
│ D  │ Top Sub-Bar (44px): [← Trail Esc] Sub-Tabs │ Extension │ ⌘K │ Clock │ │
│────├───────────────────────────────────────────┬───────────────────────────┤
│ 今 │                                           │                           │
│ 市 │ Single Scroll Viewport                    │ Optional Linked Quick-    │
│ 研 │ ([data-scroll-pane="main"],               │ Chart Split (45%,         │
│ 组 │  overflow-y: auto, zero body scrollbar)   │  J/K + Space, 5-tier bars)│
│ 系 │                                           │                           │
│────├───────────────────────────────────────────┴───────────────────────────┤
│ ⌘K │ Global Status Bar (28px): API status · T 主题 · ? · Esc · Ditto·银雾/纯炭 │
└────┴───────────────────────────────────────────────────────────────────────┘
 52px
```

- **Global Keyboard Ergonomics**:
  - `T`: instant zero-flash Mist ↔ Carbon theme toggle (ignored while typing in inputs).
  - `⌘K`: command palette with lossless focus restore when closed via `Esc`.
  - `Esc`: layered unwind — closes topmost overlay/popover/quick-chart first, then pops `trail` (`shell-trail-back`) cleanly back to origin context.
  - `?`: shortcut cheatsheet (`G T/M/F/S/B/P/R`, `J/K`, `Space`, `W`, `P`, `[`/`]`, `⌘Enter`).
- **17 Authoritative Product Routes** (single-source manifest `apps/web/src/config/route-manifest.json` shared by `audit-route-coverage.mjs`, Vitest `-heading-structure.test.tsx`, and Playwright `v15-visual-craft.spec.ts` / `n3-v15-decision-workbench.spec.ts`; zero orphan routes):
  - **Today (1)**: `/`
  - **Markets (5)**: `/markets`, `/markets/screener`, `/markets/watchlist`, `/markets/calendar`, `/instruments/$id`
  - **Research (5)**: `/research/factors`, `/research/strategies`, `/research/strategies/$id`, `/research/backtests`, `/research/backtests/$id`
  - **Portfolio (4)**: `/portfolio/signals`, `/portfolio/accounts`, `/portfolio/review`, `/portfolio/risk`
  - **System (2)**: `/system`, `/system/settings`

## Typography & 12px Hard Floor

- **4-Role Local Webfont System**: `Inter` + CJK (`Noto Sans SC`, `Source Han Sans SC`, `PingFang SC`) for UI prose; `Geist Sans` for headings; `Geist Mono` / `JetBrains Mono` with `tabular-nums slashed-zero` right-aligned for every price, return, weight, and monetary figure; `.num-currency` & `.num-decimal` de-emphasis on primary figures.
- **Hard `0.75rem` (12px) Floor**: No `text-[10px]`, `text-[11px]`, `text-[13px]`, `text-[24px]`, or negative letter-spacing (`tracking-tight`) anywhere in the codebase (enforced by `design-system-compliance.test.ts`).

## Visualization, Intraday Microstructure Primitives & Engineering Boundaries

- **Single Time-Series Engine (`ChartCockpit` on Lightweight Charts 5.3+)**:
  - 5-tier timeframes (`周 | 日 | 60m | 15m | 5m`) compressed into a 2-row `≤ 80px` control bar with `Asia/Shanghai` `MM-DD HH:mm` Data Window, `comparisonSeries` benchmark overlay, `localStorage`-persisted per-instrument drawings, right decision margin, A-share `09:30/13:00` session seams & `2.5%` limit proximity lines, draggable `◇` 1R risk sizing (`quant-decimal.ts`), hover vs pinned anchor `Δ` comparison, `1+2` asymmetric multi-chart layout, strict `[`/`]` minute replay truncation, and graceful daily fallback with one-click `恢复分钟源` retry.
  - **4 LWC 5.x `ISeriesPrimitive` Plugins** (cleanly detached & re-attached across `chart.removeSeries()`):
    1. `ReferenceLinesOverlay`: `PDH/PDL/PDC`, `ORB-15/30`, daily-reset `VWAP ±1σ/2σ`.
    2. `VolumeProfileOverlay`: right 14% width 32-bin `VPOC/VAH/VAL`, preserved cleanly in PNG exports.
    3. `CollisionPriceLabelsOverlay`: strict right-axis priority solver (`stop > plan/cost > drift > prevClose > note`) with `≥ 4px` vertical separation, `↑`/`↓` offscreen arrows, and elbow leader routing.
    4. `DecisionBracketLiveBarOverlay`: brass `[` connector bracket + hollow in-flight live candle (`is_complete=false`).
- **Pure SVG / CSS Grid Microstructure & Analytical Primitives** (`src/components/data/`):
  - `OrderBookDepthLadder` (5-level bid/ask bars, spread bps, `OBI₅`, 1R notional / depth ratio warning >25% or spread >30 bps)
  - `AuctionPrecheckBadge` (4-level dual-encoded pre-open verdict pill with `Gap_ATR`, auction vol ratio, `09:20→09:25` trend, halt/limit flags)
  - `IntradayTcaCard` (T+1 dual-caliber VWAP Alpha, T+0 lock-in 5m MAE/MFE, 5 session buckets, 3-part per-trade breakdown, Bootstrap 95% CI, `N<20` warning, coverage ratio & orthogonality note)
  - `LiveMarketPulseBar` (compact trading-session pulse bar; zero network calls & auto-hidden when closed or historical `QueryClock`)
  - Plus `d3-scale` statistical primitives (`FatTailHistogram`, `CapacityDecayChart`, `ExecutionAlphaWaterfall`), `PriceRuler`, `BrinsonAttributionChart`, `MonthlyPnlCalendarHeatmap`, `MonthlyReturnMatrix`, `StatHeatmapGrid`, `PreTrade1RCalculator`, `InstrumentAutocomplete`, `@base-ui/react` (`DittoCheckbox`, `DittoDateInput`, `QuantNumberField`, `SegmentedControl`, `Sheet`, `Popover`), `@phosphor-icons/react` `<DittoIcon />`, `WorkspaceSplitLayout`, and `@tanstack/react-table`+`virtual` `DittoTable`.
- **Machine-Enforced Architecture Boundaries**:
  - Zero `style={{` anywhere in `src/features/**` or new `src/components/data/**` primitives; zero nested rounded cards or native `<input type="checkbox"|"date">` across all 17 routes (`v15-visual-craft.spec.ts`).
  - Zero sprint-codename source/test filenames (`tooling/quality/frontend_gates.mjs`), all user-facing API errors normalized through `describeApiError` (`src/lib/api-error-text.ts`), and domain queries organized under `features/<domain>/queries/*.ts` `queryOptions()` factories.
  - Zero horizontal imports between sibling `src/features/*` slices (`dependency-cruiser.config.mjs`); cross-feature workflows live in `src/workflows/`.
  - Live polling (`useLiveQuotes`, `useTodayLivePulse`, `useLiveMicrostructure`) passes `AbortSignal` and short-circuits with zero network requests whenever `QueryClock` is `historical` or outside A-share trading hours.

## Performance & Accessibility Budgets

| Gate | Budget | Verification |
|---|---|---|
| Initial Production JS Bundle | ≤ `300 KiB` gzip (largest raw chunk ≤ `500 KiB`) | `task web-build` (`scripts/check-build-budget.mjs`) |
| Static Contrast & Token Integrity | 1,020+ four-way OKLCH pairs PASS; 0 dead tokens; 17 authoritative routes | `task web-ci` |
| API & Feature Adapter Coverage | ≥ 90% branch coverage on `src/api/**` and `src/features/*/api*` | `task web-ci` (`vitest --coverage`) |
| WCAG 2.2 AA & System E2E | 0 serious/critical `@axe-core/playwright` violations across Mist + Carbon (× CN/Intl) at `1366×768` & `1536×920` | `uv run --no-sync python -m tooling.dev.system_tests --project chromium` |
