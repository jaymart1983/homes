// Plain words for a proposal card (subsystem-shared-chat.md 7.2 and 9.2).
// The card shows the tool name and each argument before the tap. Each value is data and shows as text.
// This module has no import, so the browser tests can load it as plain TypeScript.

export interface CardRef {
	entity_type: string;
	entity_id: number;
	name: string | null;
}

export interface CardLine {
	label: string;
	value: string;
}

const TOOL_LABEL: Record<string, string> = {
	write_note: 'Save a note',
	pin_message: 'Pin a message',
	request_area_report: 'Request an area report',
	propose_data_change: 'Send a data change',
	start_cloud_job: 'Start a cloud job'
};

const STATE_LABEL: Record<string, string> = {
	done: 'Done',
	dismissed: 'Not now',
	failed: 'Failed',
	expired: 'Expired'
};

const JOB_KIND: Record<string, string> = { house_research: 'House research', candidate_scan: 'Candidate scan' };

export function toolLabel(tool: string): string {
	return TOOL_LABEL[tool] ?? words(tool);
}

export function stateLabel(state: string | null): string | null {
	return state && state !== 'open' ? (STATE_LABEL[state] ?? words(state)) : null;
}

function words(key: string): string {
	const text = key.replace(/[_-]+/g, ' ').trim();
	return text ? text[0].toUpperCase() + text.slice(1) : '';
}

function str(v: unknown): string {
	return typeof v === 'string' ? v.trim() : '';
}

function num(v: unknown): number {
	return typeof v === 'number' && Number.isFinite(v) ? v : 0;
}

function recordName(refs: CardRef[], type: string, id: number): string {
	const hit = refs.find((r) => r.entity_type === type && r.entity_id === id);
	return hit?.name ? hit.name : `${type} ${id}`;
}

function links(v: unknown, refs: CardRef[]): string {
	if (!Array.isArray(v)) return '';
	return v
		.filter((x): x is { type: string; id: number } => !!x && typeof x === 'object' && typeof (x as { type: unknown }).type === 'string')
		.map((x) => recordName(refs, x.type, num(x.id)))
		.join(', ');
}

function list(v: unknown): string {
	return Array.isArray(v) ? v.map((x) => String(x)).join(', ') : '';
}

function plain(v: unknown): string {
	if (v === null || v === undefined || v === '' || v === 0) return '';
	if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') return String(v);
	if (Array.isArray(v)) return v.length ? v.map((x) => (typeof x === 'object' ? JSON.stringify(x) : String(x))).join(', ') : '';
	return JSON.stringify(v);
}

/** Return each argument of a card as a label and a value. An empty argument is left out. */
export function argLines(tool: string, args: Record<string, unknown> | null | undefined, refs: CardRef[]): CardLine[] {
	const a = args ?? {};
	const out: CardLine[] = [];
	const add = (label: string, value: string) => {
		if (value) out.push({ label, value });
	};
	if (tool === 'write_note') {
		add('Title', str(a.title));
		add('Text', str(a.body));
		if (str(a.title)) add('Kind', words(str(a.kind)));
		add('Opinion', words(str(a.stance)));
		add('Topics', list(a.topics));
		add('About', links(a.links, refs));
		if (str(a.subject_name)) add('Subject', `${str(a.subject_kind) || 'other'}: ${str(a.subject_name)}`);
		if (str(a.mark)) add('Mark', `${words(str(a.mark))} on ${recordName(refs, str(a.mark_type), num(a.mark_id))}`);
	} else if (tool === 'pin_message') {
		add('Message', num(a.message_id) ? `#${num(a.message_id)}` : '');
		add('Title', str(a.title));
		add('Note', str(a.note));
		add('Topics', list(a.topics));
	} else if (tool === 'request_area_report') {
		add('Home', num(a.listing_id) ? recordName(refs, 'listing', num(a.listing_id)) : '');
		add('Reason', str(a.reason));
	} else if (tool === 'propose_data_change') {
		add('Change', str(a.summary));
		add('About', links(a.about, refs));
		add('Sources', list(a.source_urls));
	} else if (tool === 'start_cloud_job') {
		const kind = str(a.kind);
		add('Job', JOB_KIND[kind] ?? words(kind));
		if (kind === 'house_research') add('Home', num(a.listing_id) ? recordName(refs, 'listing', num(a.listing_id)) : '');
		if (kind === 'candidate_scan') add('Search', num(a.search_id) ? `Saved search ${num(a.search_id)}` : 'All AI-screened searches');
		add('Reason', str(a.reason));
	} else {
		for (const [key, value] of Object.entries(a)) add(words(key), plain(value));
	}
	return out;
}

/** The text of a failed card, from the stored result. The server wrote it. */
export function resultText(result: Record<string, unknown> | null | undefined): string {
	const text = result && typeof result.message === 'string' ? result.message : '';
	if (text) return text;
	const reason = result && typeof result.reason === 'string' ? result.reason : '';
	return reason ? words(reason) : '';
}
