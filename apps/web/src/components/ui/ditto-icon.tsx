import {
	ArrowCounterClockwiseIcon,
	ArrowDownIcon,
	ArrowLeftIcon,
	ArrowRightIcon,
	ArrowSquareOutIcon,
	ArrowsClockwiseIcon,
	ArrowsDownUpIcon,
	ArrowsLeftRightIcon,
	ArrowUpIcon,
	ArrowUpRightIcon,
	BellIcon,
	BookmarkSimpleIcon,
	CalendarBlankIcon,
	CaretDownIcon,
	CaretLeftIcon,
	CaretRightIcon,
	CaretUpDownIcon,
	CaretUpIcon,
	ChartBarIcon,
	ChartLineIcon,
	ChartLineUpIcon,
	CheckCircleIcon,
	CheckIcon,
	ClockCounterClockwiseIcon,
	ClockIcon,
	CodeIcon,
	CompassIcon,
	CopyIcon,
	CrosshairIcon,
	DatabaseIcon,
	DownloadSimpleIcon,
	EyeIcon,
	EyeSlashIcon,
	FileTextIcon,
	FlaskIcon,
	FunnelIcon,
	GearSixIcon,
	HouseIcon,
	InfoIcon,
	KeyboardIcon,
	LightningIcon,
	LinkSimpleIcon,
	ListChecksIcon,
	ListIcon,
	LockSimpleIcon,
	MagnifyingGlassIcon,
	MinusIcon,
	MoonIcon,
	NotePencilIcon,
	type IconProps as PhosphorIconProps,
	PlayIcon,
	PlusIcon,
	PulseIcon,
	PushPinIcon,
	ScalesIcon,
	ShieldCheckIcon,
	ShieldWarningIcon,
	SlidersHorizontalIcon,
	SparkleIcon,
	SquaresFourIcon,
	StackIcon,
	StarIcon,
	SunIcon,
	TableIcon,
	TagIcon,
	TerminalWindowIcon,
	TrashIcon,
	TrendDownIcon,
	TrendUpIcon,
	UploadSimpleIcon,
	WalletIcon,
	WarningCircleIcon,
	WarningIcon,
	XCircleIcon,
	XIcon,
} from "@phosphor-icons/react";
import type { ComponentType } from "react";

import { cn } from "@/lib/utils";

export type DittoIconWeight = "regular" | "bold" | "fill";

const PHOSPHOR_ICON_MAP = {
	"arrow-counter-clockwise": ArrowCounterClockwiseIcon,
	"arrow-down": ArrowDownIcon,
	"arrow-left": ArrowLeftIcon,
	"arrow-right": ArrowRightIcon,
	"arrow-square-out": ArrowSquareOutIcon,
	"arrow-up": ArrowUpIcon,
	"arrow-up-right": ArrowUpRightIcon,
	"arrows-clockwise": ArrowsClockwiseIcon,
	"arrows-down-up": ArrowsDownUpIcon,
	"arrows-left-right": ArrowsLeftRightIcon,
	bell: BellIcon,
	bookmark: BookmarkSimpleIcon,
	calendar: CalendarBlankIcon,
	"caret-down": CaretDownIcon,
	"caret-left": CaretLeftIcon,
	"caret-right": CaretRightIcon,
	"caret-up": CaretUpIcon,
	"caret-up-down": CaretUpDownIcon,
	"chart-bar": ChartBarIcon,
	"chart-line": ChartLineIcon,
	"chart-line-up": ChartLineUpIcon,
	check: CheckIcon,
	"check-circle": CheckCircleIcon,
	clock: ClockIcon,
	"clock-history": ClockCounterClockwiseIcon,
	code: CodeIcon,
	compass: CompassIcon,
	copy: CopyIcon,
	crosshair: CrosshairIcon,
	database: DatabaseIcon,
	download: DownloadSimpleIcon,
	eye: EyeIcon,
	"eye-slash": EyeSlashIcon,
	"file-text": FileTextIcon,
	flask: FlaskIcon,
	funnel: FunnelIcon,
	gear: GearSixIcon,
	house: HouseIcon,
	info: InfoIcon,
	keyboard: KeyboardIcon,
	layers: StackIcon,
	lightning: LightningIcon,
	link: LinkSimpleIcon,
	list: ListIcon,
	"list-checks": ListChecksIcon,
	lock: LockSimpleIcon,
	minus: MinusIcon,
	moon: MoonIcon,
	"note-pencil": NotePencilIcon,
	pin: PushPinIcon,
	play: PlayIcon,
	plus: PlusIcon,
	pulse: PulseIcon,
	scales: ScalesIcon,
	search: MagnifyingGlassIcon,
	"shield-check": ShieldCheckIcon,
	"shield-warning": ShieldWarningIcon,
	sliders: SlidersHorizontalIcon,
	sparkle: SparkleIcon,
	squares: SquaresFourIcon,
	star: StarIcon,
	sun: SunIcon,
	table: TableIcon,
	tag: TagIcon,
	terminal: TerminalWindowIcon,
	trash: TrashIcon,
	"trend-down": TrendDownIcon,
	"trend-up": TrendUpIcon,
	upload: UploadSimpleIcon,
	wallet: WalletIcon,
	warning: WarningIcon,
	"warning-circle": WarningCircleIcon,
	x: XIcon,
	"x-circle": XCircleIcon,
} as const satisfies Record<string, ComponentType<PhosphorIconProps>>;

/**
 * 12 pixel-aligned (`16×16` integer viewBox) proprietary quantitative SVG icons:
 * eliminates bare Unicode glyphs (`○/◇/●/▲/▼`) and cross-OS baseline drift.
 */
export type QuantGlyphName =
	| "decision-plan"
	| "decision-live"
	| "decision-booked"
	| "direction-up"
	| "direction-down"
	| "vwap-band"
	| "vpoc-marker"
	| "decision-bracket"
	| "sync-lock"
	| "stop-bullet"
	| "rank-wedge"
	| "lot-stack";

export type DittoIconName = keyof typeof PHOSPHOR_ICON_MAP | QuantGlyphName;

export interface DittoIconProps {
	readonly name: DittoIconName;
	readonly size?: number;
	readonly weight?: DittoIconWeight;
	readonly className?: string;
	readonly "aria-label"?: string;
}

function renderQuantGlyphBody(name: QuantGlyphName) {
	switch (name) {
		case "decision-plan":
			return <circle cx="8" cy="8" r="4.5" stroke="currentColor" strokeWidth="1.75" />;
		case "decision-live":
			return <path d="M8 2.5L13.5 8L8 13.5L2.5 8Z" stroke="currentColor" strokeWidth="1.75" strokeLinejoin="round" />;
		case "decision-booked":
			return <circle cx="8" cy="8" r="4.5" fill="currentColor" />;
		case "direction-up":
			return <path d="M8 4L13 11.5H3L8 4Z" fill="currentColor" />;
		case "direction-down":
			return <path d="M8 12L3 4.5H13L8 12Z" fill="currentColor" />;
		case "vwap-band":
			return (
				<>
					<path d="M2 5L7 4L14 6" stroke="currentColor" strokeWidth="1.25" strokeDasharray="2 2" />
					<path d="M2 8L7 7L14 9" stroke="currentColor" strokeWidth="1.75" />
					<path d="M2 11L7 10L14 12" stroke="currentColor" strokeWidth="1.25" strokeDasharray="2 2" />
				</>
			);
		case "vpoc-marker":
			return (
				<>
					<rect x="2" y="3" width="5" height="2" fill="currentColor" opacity="0.45" />
					<rect x="2" y="7" width="12" height="2" fill="currentColor" />
					<rect x="2" y="11" width="7" height="2" fill="currentColor" opacity="0.45" />
				</>
			);
		case "decision-bracket":
			return (
				<>
					<path
						d="M11 3H6V13H11"
						stroke="currentColor"
						strokeWidth="1.75"
						strokeLinecap="square"
						strokeLinejoin="miter"
					/>
					<circle cx="11" cy="8" r="1.5" fill="currentColor" />
				</>
			);
		case "sync-lock":
			return (
				<>
					<circle cx="8" cy="8" r="5" stroke="currentColor" strokeWidth="1.5" />
					<circle cx="8" cy="8" r="2" fill="currentColor" />
				</>
			);
		case "stop-bullet":
			return (
				<>
					<line x1="2" y1="8" x2="14" y2="8" stroke="currentColor" strokeWidth="1.5" opacity="0.4" />
					<line x1="5" y1="4" x2="5" y2="12" stroke="currentColor" strokeWidth="1.75" />
					<circle cx="11" cy="8" r="2.25" fill="currentColor" />
				</>
			);
		case "rank-wedge":
			return (
				<>
					<circle cx="3.5" cy="8" r="2" stroke="currentColor" strokeWidth="1.5" />
					<path d="M6 7.4L12.5 6V10L6 8.6Z" fill="currentColor" />
					<line x1="13" y1="4.5" x2="13" y2="11.5" stroke="currentColor" strokeWidth="1.75" />
				</>
			);
		case "lot-stack":
			return (
				<>
					<rect x="2" y="3" width="12" height="2.5" rx="0.5" fill="currentColor" />
					<rect x="2" y="6.75" width="9" height="2.5" rx="0.5" fill="currentColor" opacity="0.7" />
					<rect x="2" y="10.5" width="6" height="2.5" rx="0.5" stroke="currentColor" strokeWidth="1.25" />
				</>
			);
	}
}

function renderQuantGlyph(name: QuantGlyphName, size: number, className?: string, ariaLabel?: string) {
	const body = renderQuantGlyphBody(name);
	if (ariaLabel) {
		return (
			<svg
				width={size}
				height={size}
				viewBox="0 0 16 16"
				fill="none"
				className={className}
				data-icon={name}
				role="img"
				aria-label={ariaLabel}
				xmlns="http://www.w3.org/2000/svg"
			>
				<title>{ariaLabel}</title>
				{body}
			</svg>
		);
	}
	return (
		<svg
			width={size}
			height={size}
			viewBox="0 0 16 16"
			fill="none"
			className={className}
			data-icon={name}
			aria-hidden="true"
			xmlns="http://www.w3.org/2000/svg"
		>
			{body}
		</svg>
	);
}

function isQuantGlyph(name: DittoIconName): name is QuantGlyphName {
	return !(name in PHOSPHOR_ICON_MAP);
}

/**
 * Single controlled icon gateway for Ditto Workstation V15.
 * - `16px` defaults to `regular`
 * - `<= 14px` defaults to `bold` to prevent subpixel hairlines on HiDPI/1x screens
 * - Active rail/pin/star indicators pass `weight="fill"`.
 */
export function DittoIcon({ name, size = 16, weight, className, "aria-label": ariaLabel }: DittoIconProps) {
	if (isQuantGlyph(name)) {
		return renderQuantGlyph(name, size, className, ariaLabel);
	}
	const resolvedWeight: DittoIconWeight = weight ?? (size <= 14 ? "bold" : "regular");
	const IconComp = PHOSPHOR_ICON_MAP[name];
	return (
		<span
			role="img"
			data-icon={name}
			aria-label={ariaLabel}
			aria-hidden={ariaLabel ? undefined : true}
			className={cn("inline-flex shrink-0 items-center justify-center leading-none", className)}
		>
			<IconComp size={size} weight={resolvedWeight} />
		</span>
	);
}
