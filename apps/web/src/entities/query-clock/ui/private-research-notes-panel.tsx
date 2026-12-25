import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { describeApiError } from "@/lib/api-error-text";
import {
	createPrivateNote,
	deletePrivateNote,
	type PrivateResearchNoteResponse,
	researchWorkspaceKeys,
	updatePrivateNote,
} from "../api/research-workspace";
import { researchWorkspaceQueries } from "../queries/research-workspace-queries";

export interface PrivateResearchNotesPanelProps {
	readonly snapshotAsOfDate: string;
	readonly subjectType: string;
	readonly subjectId: string;
	readonly isHistoricalMode: boolean;
	readonly retentionLabel?: string | undefined;
	readonly title?: string | undefined;
}

/**
 * Persisted Snapshot-Bound Private Research Notes panel (SQLite Tier-1 backed):
 * Explicitly bound to `snapshot_as_of_date` and remains WRITABLE even when QueryClock
 * is in historical snapshot read-only mode (Q10 Layer 1 rule).
 */
export function PrivateResearchNotesPanel({
	snapshotAsOfDate,
	subjectType,
	subjectId,
	isHistoricalMode,
	retentionLabel = "长期保留（本地 SQLite · 随账户备份）",
	title = "私人研究手记（绑定快照日）",
}: PrivateResearchNotesPanelProps) {
	const queryClient = useQueryClient();
	const [draft, setDraft] = useState("");
	const [editingId, setEditingId] = useState<string | null>(null);
	const [editDraft, setEditDraft] = useState("");
	const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

	const queryParams = { snapshotAsOfDate, subjectType, subjectId };
	const queryKey = researchWorkspaceKeys.privateNotes(queryParams);

	const notesQuery = useQuery(
		researchWorkspaceQueries.privateNotes(queryParams, {
			enabled: Boolean(snapshotAsOfDate && subjectType && subjectId),
		}),
	);

	const createMutation = useMutation({
		mutationFn: (content: string) =>
			createPrivateNote({
				snapshot_as_of_date: snapshotAsOfDate,
				subject_type: subjectType,
				subject_id: subjectId,
				content,
			}),
		onSuccess: () => {
			setDraft("");
			void queryClient.invalidateQueries({ queryKey });
		},
	});

	const updateMutation = useMutation({
		mutationFn: ({ noteId, content }: { readonly noteId: string; readonly content: string }) =>
			updatePrivateNote(noteId, { content, snapshot_as_of_date: snapshotAsOfDate }),
		onSuccess: () => {
			setEditingId(null);
			setEditDraft("");
			void queryClient.invalidateQueries({ queryKey });
		},
	});

	const deleteMutation = useMutation({
		mutationFn: (noteId: string) => deletePrivateNote(noteId),
		onSuccess: () => {
			setConfirmDeleteId(null);
			void queryClient.invalidateQueries({ queryKey });
		},
	});

	const notes: readonly PrivateResearchNoteResponse[] = notesQuery.data?.notes ?? [];

	return (
		<section
			aria-label={title}
			data-testid="private-notes-panel"
			className="space-y-2 rounded-(--radius-4) border border-(--border-subtle) bg-(--surface-panel-base) p-3 text-xs"
		>
			<header className="flex flex-wrap items-center justify-between gap-2 border-b border-(--border-subtle) pb-1.5">
				<div className="flex flex-wrap items-center gap-2">
					<h3 className="font-semibold text-(--text-primary)">{title}</h3>
					<span
						data-testid="private-notes-snapshot-badge"
						className="rounded-(--radius-2) border border-(--border-subtle) bg-(--surface-canvas) px-1.5 py-0.5 font-data text-xs text-(--text-secondary) tabular-nums"
					>
						快照日 {snapshotAsOfDate} · 对象 {subjectType}#{subjectId} · 私人研究范围 · {retentionLabel}
					</span>
				</div>
				{isHistoricalMode && (
					<span className="rounded-(--radius-2) border border-(--brand-accent) bg-(--brand-accent-subtle) px-1.5 py-0.5 text-xs font-medium text-(--brand-accent)">
						历史快照下允许记录私人手记
					</span>
				)}
			</header>

			<div className="flex flex-col gap-2 sm:flex-row">
				<input
					type="text"
					aria-label="私人研究手记内容"
					data-testid="private-note-input"
					value={draft}
					onChange={(e) => setDraft(e.currentTarget.value)}
					placeholder={`记录绑定快照日 ${snapshotAsOfDate} 的私人观察与假设…`}
					className="h-8 min-w-0 flex-1 rounded-(--radius-3) border border-(--border-default) bg-(--surface-canvas) px-2.5 text-xs text-(--text-primary) placeholder:text-(--text-tertiary) focus-visible:outline-2 focus-visible:outline-(--border-focus)"
				/>
				<Button
					type="button"
					size="xs"
					data-testid="private-note-save"
					disabled={!draft.trim() || createMutation.isPending}
					onClick={() => createMutation.mutate(draft.trim())}
				>
					{createMutation.isPending ? "保存中…" : "记入私人手记"}
				</Button>
			</div>

			{createMutation.isError && (
				<p role="alert" className="text-xs text-(--status-danger-fg)">
					保存手记失败：{describeApiError(createMutation.error, "请稍后重试")}
				</p>
			)}
			{updateMutation.isError && (
				<p role="alert" className="text-xs text-(--status-danger-fg)">
					更新手记失败：{describeApiError(updateMutation.error, "请稍后重试")}
				</p>
			)}
			{deleteMutation.isError && (
				<p role="alert" className="text-xs text-(--status-danger-fg)">
					删除手记失败：{describeApiError(deleteMutation.error, "请稍后重试")}
				</p>
			)}

			{notesQuery.isLoading ? (
				<p className="text-(--text-tertiary)">正在读取该快照日私人手记…</p>
			) : notesQuery.isError ? (
				<div
					role="alert"
					className="flex flex-wrap items-center justify-between gap-2 rounded-(--radius-3) border border-(--status-danger-fg)/50 bg-(--status-danger-bg) px-2.5 py-2 text-xs text-(--status-danger-fg)"
				>
					<span>读取私人手记失败：{describeApiError(notesQuery.error, "请稍后重试")}</span>
					<Button type="button" size="xs" variant="outline" onClick={() => void notesQuery.refetch()}>
						重试
					</Button>
				</div>
			) : notes.length === 0 ? (
				<p className="text-(--text-tertiary)">快照日 {snapshotAsOfDate} 暂无私人手记。</p>
			) : (
				<ul className="space-y-1.5">
					{notes.map((note) => {
						const isEditing = editingId === note.note_id;
						return (
							<li
								key={note.note_id}
								data-testid={`private-note-item-${note.note_id}`}
								className="rounded-(--radius-3) border border-(--border-subtle) bg-(--surface-canvas) p-2"
							>
								{isEditing ? (
									<div className="flex flex-wrap items-center gap-2">
										<input
											type="text"
											aria-label="编辑私人手记"
											value={editDraft}
											onChange={(e) => setEditDraft(e.currentTarget.value)}
											className="h-7 min-w-0 flex-1 rounded-(--radius-2) border border-(--border-default) bg-(--surface-panel-base) px-2 text-xs text-(--text-primary)"
										/>
										<Button
											type="button"
											size="xs"
											disabled={!editDraft.trim() || updateMutation.isPending}
											onClick={() => updateMutation.mutate({ noteId: note.note_id, content: editDraft.trim() })}
										>
											更新
										</Button>
										<Button
											type="button"
											size="xs"
											variant="outline"
											onClick={() => {
												setEditingId(null);
												updateMutation.reset();
											}}
										>
											取消
										</Button>
									</div>
								) : (
									<div className="flex flex-wrap items-start justify-between gap-2">
										<div className="min-w-0 flex-1">
											<p className="text-(--text-primary)">{note.content}</p>
											<p className="mt-0.5 font-data text-xs text-(--text-tertiary)">
												快照 {note.snapshot_as_of_date} · 更新 {note.updated_at.slice(0, 16).replace("T", " ")}
											</p>
										</div>
										<div className="flex shrink-0 items-center gap-1.5">
											<button
												type="button"
												onClick={() => {
													setConfirmDeleteId(null);
													setEditingId(note.note_id);
													setEditDraft(note.content);
												}}
												className="text-xs text-(--text-secondary) hover:text-(--text-primary) hover:underline"
											>
												编辑
											</button>
											{confirmDeleteId === note.note_id ? (
												<span className="inline-flex items-center gap-1">
													<Button
														type="button"
														size="xs"
														variant="destructive"
														data-testid={`private-note-delete-confirm-${note.note_id}`}
														disabled={deleteMutation.isPending}
														onClick={() => deleteMutation.mutate(note.note_id)}
													>
														确认删除
													</Button>
													<Button type="button" size="xs" variant="outline" onClick={() => setConfirmDeleteId(null)}>
														取消
													</Button>
												</span>
											) : (
												<button
													type="button"
													data-testid={`private-note-delete-${note.note_id}`}
													disabled={deleteMutation.isPending}
													onClick={() => setConfirmDeleteId(note.note_id)}
													className="text-xs text-(--status-danger-fg) hover:underline"
												>
													删除
												</button>
											)}
										</div>
									</div>
								)}
							</li>
						);
					})}
				</ul>
			)}
		</section>
	);
}
