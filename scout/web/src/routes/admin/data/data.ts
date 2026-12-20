// Shared types and text helpers of the Data destination (explorer, review list, recent changes).
// Each function returns plain text. No function returns HTML.

import { cellText } from '../../../lib/format';

export interface TableRef {
	schema: string;
	name: string;
	kind: string;
	label: string | null;
	comment: string | null;
	estimated_rows: number;
	primary_key: string[];
}

export interface Column {
	name: string;
	type: string;
	kind: string;
	comment: string | null;
	sortable: boolean;
	generated: boolean;
	not_null: boolean;
}

export interface TableInfo extends TableRef {
	columns: Column[];
}

export interface ColumnEdit {
	editable: boolean;
	reason: string | null;
	choices: string[] | null;
}

export interface EditInfo {
	editable: boolean;
	reason: string | null;
	can_hide: boolean;
	hide_column: string | null;
	owner_column: string | null;
	columns: Record<string, ColumnEdit>;
}

export type Row = Record<string, unknown>;

export interface AuditRow {
	id: number;
	at: string;
	actor: string;
	actor_label: string | null;
	channel: string;
	route: string | null;
	table_name?: string;
	row_id?: string;
	action: string;
	field: string | null;
	old_value: unknown;
	new_value: unknown;
	change_set_id?: number | null;
	ai?: boolean;
}

export interface ChangeSetRow {
	id: number;
	actor: string;
	actor_label: string | null;
	origin: string;
	submission_id: number | null;
	created_at: string;
	undone_at: string | null;
	undone_by: string | null;
	undone_by_label: string | null;
	change_count: number;
	tables: string[];
	ai: boolean;
	can_undo: boolean;
}

export interface ReviewChoice {
	id: string;
	label: string;
}

export interface ReviewItem {
	id: number;
	kind: string;
	refs: Record<string, unknown>;
	summary: string;
	state: string;
	created_at: string;
	decided_by: string | null;
	decided_by_label: string | null;
	decided_at: string | null;
	has_handler: boolean;
	choices: ReviewChoice[];
}

/** Meta columns. The lists show them in a separate, smaller line. */
export const META_FIELDS = new Set(['locked_fields', 'field_source']);

/** True when an actor text is an AI actor (ai:<user id>:<client>). */
export function isAiActor(actor: unknown): boolean {
	return typeof actor === 'string' && actor.startsWith('ai:');
}

/** True when a row was added by an AI, or is still unreviewed after the parser added it. */
export function isAiRow(row: Row): boolean {
	return isAiActor(row.created_by) || row.review_state === 'unreviewed';
}

/** True when the last change of a row came from an AI. */
export function isAiChanged(row: Row): boolean {
	return !isAiActor(row.created_by) && isAiActor(row.updated_by);
}

const KIND_LABELS: Record<string, string> = {
	conflict: 'Conflict',
	important_change: 'Important change',
	needs_research: 'Needs research',
	unreviewed_record: 'New record from AI',
	preference_conflict: 'Preference conflict',
	criterion_suggestion: 'Criterion suggestion'
};

export function kindLabel(kind: string): string {
	return KIND_LABELS[kind] ?? kind;
}

const ORIGIN_LABELS: Record<string, string> = {
	ui: 'App',
	explorer: 'Explorer',
	mcp: 'AI app',
	parser: 'Homes AI',
	agent: 'Agent',
	migration: 'Migration'
};

export function originLabel(origin: string): string {
	return ORIGIN_LABELS[origin] ?? origin;
}

/** Short text of a value. Long text gets an ellipsis. */
export function valueText(v: unknown, max = 120): string {
	if (v === null || v === undefined) return '(empty)';
	const t = cellText(v);
	return t.length > max ? t.slice(0, max) + '…' : t;
}

export function actionText(a: AuditRow): string {
	switch (a.action) {
		case 'insert':
			return 'Added the row';
		case 'hide':
			return 'Hid the row';
		case 'unhide':
			return 'Showed the row again';
		case 'undo':
			return a.field ? `Undo: ${a.field}` : 'Undo: row';
		default:
			return a.field ?? a.action;
	}
}

export function when(v: string | null | undefined): string {
	if (!v) return '';
	const d = new Date(v);
	if (Number.isNaN(d.getTime())) return v;
	return d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

/** The key of a row as an object of the primary key columns. Null when a key value is missing. */
export function rowKey(table: TableRef, row: Row): Record<string, string | number> | null {
	if (!table.primary_key.length) return null;
	const key: Record<string, string | number> = {};
	for (const col of table.primary_key) {
		const v = row[col];
		if (typeof v === 'number' || typeof v === 'string') key[col] = v;
		else return null;
	}
	return key;
}

/** The audit row id of a row: the key value, or a JSON object for a key of more columns. */
export function auditRowId(table: TableRef, row: Row): string | null {
	const key = rowKey(table, row);
	if (!key) return null;
	if (table.primary_key.length === 1) return String(key[table.primary_key[0]]);
	const sorted: Record<string, string> = {};
	for (const k of [...table.primary_key].sort()) sorted[k] = String(key[k]);
	return JSON.stringify(sorted);
}
