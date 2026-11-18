// Pure state rules of the AiR thread view. No import of a Svelte module.
// The unit tests load this module as plain TypeScript.
import type { AirAction, AirRef, Msg, Run, Spend } from './types';

/** The text of one AiR reply in progress. nextSeq null: the client does not know the position yet. */
export interface StreamBuf {
	body: string;
	nextSeq: number | null;
	pending: Map<number, string>;
}

export function newStream(): StreamBuf {
	return { body: '', nextSeq: null, pending: new Map() };
}

function drain(buf: StreamBuf): void {
	while (buf.nextSeq !== null && buf.pending.has(buf.nextSeq)) {
		buf.body += buf.pending.get(buf.nextSeq);
		buf.pending.delete(buf.nextSeq);
		buf.nextSeq++;
	}
}

/**
 * Set the text and the next delta number from a known state (for example the stored body of the reply).
 * Drop each kept delta that the text holds already. Append each later delta in order.
 * An older state than the current position changes nothing.
 */
export function align(buf: StreamBuf, body: string, nextSeq: number): StreamBuf {
	if (buf.nextSeq !== null && nextSeq <= buf.nextSeq) return buf;
	const out: StreamBuf = { body, nextSeq, pending: new Map() };
	for (const [seq, text] of buf.pending) if (seq >= nextSeq) out.pending.set(seq, text);
	drain(out);
	return out;
}

/**
 * Add one delta event. A repeated delta changes nothing. A delta that comes too early waits.
 * The first delta of a reply with no known position starts at seq 0.
 */
export function addDelta(buf: StreamBuf, seq: number, text: string): StreamBuf {
	if (buf.nextSeq !== null && seq < buf.nextSeq) return buf;
	const out: StreamBuf = { body: buf.body, nextSeq: buf.nextSeq ?? 0, pending: new Map(buf.pending) };
	out.pending.set(seq, text);
	drain(out);
	return out;
}

/** True when a delta waits for an earlier delta that did not come. */
export function hasGap(buf: StreamBuf): boolean {
	return buf.nextSeq !== null && buf.pending.size > 0;
}

interface HasId {
	id: number;
}

/** Put an item in the list, sorted by id. An item with the same id is replaced. */
export function upsert<T extends HasId>(list: T[], item: T): T[] {
	const at = list.findIndex((m) => m.id === item.id);
	if (at >= 0) {
		const out = list.slice();
		out[at] = item;
		return out;
	}
	const out = [...list, item];
	out.sort((a, b) => a.id - b.id);
	return out;
}

/** Return the highest message id, or 0 for an empty list. */
export function lastId(list: HasId[]): number {
	let best = 0;
	for (const m of list) if (m.id > best) best = m.id;
	return best;
}

/** The poll start: before the first reply that still streams, so its end comes again. Else the last id. */
export function pollAfter(list: (HasId & { state?: string })[]): number {
	let first = 0;
	for (const m of list) if (m.state === 'streaming' && (first === 0 || m.id < first)) first = m.id;
	return first > 0 ? first - 1 : lastId(list);
}

/** The reconnect wait of the event stream: 1, 2, 4 ... 30 seconds. */
export function backoffMs(attempt: number): number {
	return Math.min(30_000, 1000 * 2 ** Math.max(0, Math.min(attempt, 10)));
}

/** The body to show for a message: the streamed text while the reply streams. */
export function shownBody(msg: Msg, buf: StreamBuf | undefined): string {
	if (msg.state === 'streaming' && buf && buf.body.length >= msg.body.length) return buf.body;
	return msg.body;
}

// Text helpers ----------------------------------------------------------------------------------------

export type ScopeMode = 'view' | 'saved_area' | 'all';

/** The default scope of a message: saved_area when a Saved Area is selected, else view. AiR asks when the text is not clear. */
export function defaultMode(hasSavedArea: boolean): ScopeMode {
	return hasSavedArea ? 'saved_area' : 'view';
}

/** A reply with no event for this time shows as failed, with Retry. */
export const STALE_MS = 60_000;

/** True when a streaming reply had no event for STALE_MS. */
export function isStale(msg: Msg, lastEventAt: number, now: number): boolean {
	return msg.state === 'streaming' && now - lastEventAt > STALE_MS;
}

/** The last user message and the AiR reply after it, or null. Revert and Retry act on this pair. */
export function lastExchange(list: Msg[]): { user: Msg; reply: Msg | null } | null {
	for (let i = list.length - 1; i >= 0; i--) {
		if (list[i].role !== 'user') continue;
		const reply = list.slice(i + 1).find((m) => m.role === 'air') ?? null;
		return { user: list[i], reply };
	}
	return null;
}

function usd(value: number, digits: number): string {
	return '$' + (Number.isFinite(value) ? value : 0).toFixed(digits);
}

function capText(cap: number): string {
	return Number.isInteger(cap) ? usd(cap, 0) : usd(cap, 2);
}

/** Usage only, for example "$12.30 this month" (owner, 2026-11-17). The cap is in the tooltip. */
export function spendLine(spend: Spend): string {
	return `${usd(spend.spent_usd, 2)} this month`;
}

/** The tooltip of the spend line, for example "AI cost this month. Limit $100." */
export function spendTitle(spend: Spend): string {
	return `AI cost this month. Limit ${capText(spend.cap_usd)}.`;
}

/** The text that shows when the monthly cap is reached. */
export function capReachedText(spend: Spend): string {
	return `AiR reached the monthly limit of ${capText(spend.cap_usd)}. It works again on ${spend.resets_on}.`;
}

/** True when a run can still be cancelled. */
export function runActive(run: Run): boolean {
	return run.state === 'queued' || run.state === 'running';
}

/** The short name of a run kind, for example "Photo review". */
export function runKindText(kind: string): string {
	if (kind === 'data_review') return 'Full review';
	const text = kind.replace(/_/g, ' ');
	return text.charAt(0).toUpperCase() + text.slice(1);
}

/** The short text of a final run state. */
export function runEndText(run: Run): string {
	if (run.state === 'cap_reached') return 'stopped: over the money left';
	return run.state === 'cancelled' ? 'cancelled' : run.state;
}

/** One line for the active runs at the top of the thread, for example "Researching · Photo review 3/10". */
export function activeRunsLine(runs: Run[]): string {
	const active = runs.filter(runActive);
	if (!active.length) return '';
	const first = active[0];
	const more = active.length > 1 ? ` +${active.length - 1}` : '';
	const step = first.state === 'queued' ? 'queued' : progressText(first);
	return `Researching · ${runKindText(first.kind)} ${step}${more}`;
}

export type TimelineItem = { kind: 'msg'; msg: Msg } | { kind: 'run'; run: Run };

/**
 * The messages with each finished run as one compact line at its end time.
 * Active runs are not in the timeline. They show in the status line at the top.
 */
export function timeline(messages: Msg[], runs: Run[]): TimelineItem[] {
	const ended = runs
		.filter((r) => !runActive(r))
		.map((r) => ({ r, at: Date.parse(r.finished_at ?? r.created_at ?? '') }))
		.sort((a, b) => (a.at || 0) - (b.at || 0) || a.r.id - b.r.id);
	const out: TimelineItem[] = [];
	let i = 0;
	for (const m of messages) {
		const at = Date.parse(m.created_at);
		while (i < ended.length && Number.isFinite(ended[i].at) && Number.isFinite(at) && ended[i].at <= at) {
			out.push({ kind: 'run', run: ended[i].r });
			i += 1;
		}
		out.push({ kind: 'msg', msg: m });
	}
	for (; i < ended.length; i += 1) out.push({ kind: 'run', run: ended[i].r });
	return out;
}

/** For example "12/40". */
export function progressText(run: Run): string {
	return `${run.progress.done}/${run.progress.total}`;
}

/** Map AiR refs to the Ref type of lib/text (listing, place and event only). */
export function textRefs(refs: AirRef[]): { entity_type: 'listing' | 'place' | 'event'; entity_id: number; name: string | null }[] {
	const out: { entity_type: 'listing' | 'place' | 'event'; entity_id: number; name: string | null }[] = [];
	for (const r of refs) {
		if (r.type === 'listing' || r.type === 'place' || r.type === 'event') out.push({ entity_type: r.type, entity_id: r.id, name: r.label });
	}
	return out;
}

/** The refs that show as links under the message: Files only. Listings, places and events show inline in the text. */
export function chipRefs(refs: AirRef[]): AirRef[] {
	return refs.filter((r) => r.type === 'file');
}

/** A new client id for message idempotency. */
export function newClientId(): string {
	const c = (globalThis as { crypto?: Crypto }).crypto;
	if (c && typeof c.randomUUID === 'function') return c.randomUUID();
	return 'c-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 12);
}

/** The quick-reply buttons to show under a message: only on a done AiR reply with no user message after it. */
export function replyActions(list: Msg[], msg: Msg): AirAction[] {
	if (msg.role !== 'air' || msg.state !== 'done' || !msg.actions?.length) return [];
	const at = list.findIndex((m) => m.id === msg.id);
	if (at < 0 || list.slice(at + 1).some((m) => m.role === 'user')) return [];
	return msg.actions.filter((a) => a && typeof a.label === 'string' && typeof a.reply === 'string' && a.reply.trim() !== '').slice(0, 4);
}
