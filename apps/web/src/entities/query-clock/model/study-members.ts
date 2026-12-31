import { useEffect, useMemo, useState } from "react";
import type { ResearchStudyDraftResponse } from "../api/research-workspace";

export function studyMemberSnapshot(origin: ResearchStudyDraftResponse["origin_snapshot"]) {
	const digest = origin["member_digest"];
	const count = origin["member_count"];
	if (digest == null && count == null) return null;
	const validCount = typeof count === "number" && Number.isSafeInteger(count) && count > 0;
	return {
		digest: typeof digest === "string" && /^[a-f0-9]{64}$/.test(digest) ? digest : null,
		count: validCount ? count : null,
		invalidCount: count != null && !validCount,
	};
}

type StudyMemberSnapshot = ReturnType<typeof studyMemberSnapshot>;

function compareMembers(saved: StudyMemberSnapshot, count: number, digest: string | null | undefined) {
	if (!saved?.digest) return "missing";
	if (!count || digest === null) return "unavailable";
	if (digest === undefined) return "pending";
	if (digest !== saved.digest) return "different";
	if (saved.invalidCount || (saved.count !== null && saved.count !== count)) return "countMismatch";
	return "matched";
}

/** Factor research and Strategy Studio compare the same sorted instrument IDs. */
export function useStudyMembers(ids: readonly number[] | null | undefined, saved: StudyMemberSnapshot = null) {
	const members = useMemo(() => (ids?.length ? [...ids].sort((a, b) => a - b).join(",") : ""), [ids]);
	const digest = useMemberDigest(members);
	return { members, digest, comparison: compareMembers(saved, ids?.length ?? 0, digest) };
}

/** The snapshot holds a bounded fingerprint, never a second copy of every security. */
function useMemberDigest(members: string) {
	const [result, setResult] = useState<{ members: string; digest: string | null } | null>(null);
	useEffect(() => {
		if (!members) return;
		let active = true;
		const compute = async () => {
			const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(members));
			return Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, "0")).join("");
		};
		void compute().then(
			(digest) => {
				if (active) setResult({ members, digest });
			},
			() => {
				if (active) setResult({ members, digest: null });
			},
		);
		return () => {
			active = false;
		};
	}, [members]);
	return !members ? null : result?.members === members ? result.digest : undefined;
}
