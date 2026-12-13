const PINYIN_BOUNDARIES: ReadonlyArray<readonly [string, string]> = [
	["a", "阿"],
	["b", "芭"],
	["c", "擦"],
	["d", "搭"],
	["e", "蛾"],
	["f", "发"],
	["g", "噶"],
	["h", "哈"],
	["j", "击"],
	["k", "喀"],
	["l", "垃"],
	["m", "妈"],
	["n", "拿"],
	["o", "哦"],
	["p", "啪"],
	["q", "期"],
	["r", "然"],
	["s", "撒"],
	["t", "塌"],
	["w", "挖"],
	["x", "昔"],
	["y", "压"],
	["z", "匝"],
];

const zhCollator = new Intl.Collator("zh-Hans-CN");

/** Extract ASCII letters/digits and Chinese pinyin initials for local fuzzy lookup. */
export function toPinyinInitials(text: string): string {
	let result = "";
	for (const ch of text) {
		if (/[a-zA-Z0-9]/u.test(ch)) {
			result += ch.toLowerCase();
			continue;
		}
		if (ch < "\u4e00" || ch > "\u9fff") continue;
		let matched = "";
		for (let i = PINYIN_BOUNDARIES.length - 1; i >= 0; i--) {
			const boundary = PINYIN_BOUNDARIES[i];
			if (boundary && zhCollator.compare(ch, boundary[1]) >= 0) {
				matched = boundary[0];
				break;
			}
		}
		result += matched;
	}
	return result;
}
