// State rules of the thread view (subsystem-shared-chat.md 6 and 7.2). Pure functions, no import.
// The browser tests load this module as plain TypeScript.

/** The text of one AI reply in progress. nextSeq null: the client does not know the position yet. */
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
 * Set the text and the next delta number from the server (GET /api/threads/{id}/streaming).
 * Drop each kept delta that the text holds already. Append each later delta in order.
 * An older snapshot than the current position changes nothing.
 */
export function align(buf: StreamBuf, body: string, nextSeq: number): StreamBuf {
	if (buf.nextSeq !== null && nextSeq <= buf.nextSeq) return buf;
	const out: StreamBuf = { body, nextSeq, pending: new Map() };
	for (const [seq, text] of buf.pending) if (seq >= nextSeq) out.pending.set(seq, text);
	drain(out);
	return out;
}

/** Add one chat.delta event. A repeated delta changes nothing. A delta that comes too early waits. */
export function addDelta(buf: StreamBuf, seq: number, text: string): StreamBuf {
	if (buf.nextSeq !== null && seq < buf.nextSeq) return buf;
	const out: StreamBuf = { body: buf.body, nextSeq: buf.nextSeq, pending: new Map(buf.pending) };
	out.pending.set(seq, text);
	drain(out);
	return out;
}

/** True when a delta waits for an earlier delta that did not come. The client then asks for a snapshot. */
export function hasGap(buf: StreamBuf): boolean {
	return buf.nextSeq !== null && buf.pending.size > 0;
}

interface HasId {
	message_id: number;
}

/** Put a message in the list, sorted by id. A message with the same id is replaced. */
export function upsert<T extends HasId>(list: T[], msg: T): T[] {
	const at = list.findIndex((m) => m.message_id === msg.message_id);
	if (at >= 0) {
		const out = list.slice();
		out[at] = msg;
		return out;
	}
	const out = [...list, msg];
	out.sort((a, b) => a.message_id - b.message_id);
	return out;
}

export interface Mark {
	user_id: number;
	person: string;
	last_read_id: number;
}

/** Put a read mark in the list. A mark never moves back. */
export function upsertMark<T extends Mark>(marks: T[], mark: T): T[] {
	const old = marks.find((m) => m.user_id === mark.user_id);
	if (old && old.last_read_id >= mark.last_read_id) return marks;
	return [...marks.filter((m) => m.user_id !== mark.user_id), mark];
}

/**
 * Return the "Seen by" names for each message id.
 * A name goes under the last loaded message that the other person read. The viewer is left out.
 */
export function seenBy(messageIds: number[], marks: Mark[], viewerId: number): Map<number, string[]> {
	const out = new Map<number, string[]>();
	for (const mark of marks) {
		if (mark.user_id === viewerId) continue;
		let best = 0;
		for (const id of messageIds) if (id <= mark.last_read_id && id > best) best = id;
		if (!best) continue;
		out.set(best, [...(out.get(best) ?? []), mark.person]);
	}
	return out;
}

/** The composer text ends with a start of "@scout". Return the typed part, or null. */
export function mentionPrefix(text: string, caret: number): string | null {
	const m = /(^|[\s(])(@[a-z]{0,5})$/i.exec(text.slice(0, caret));
	if (!m) return null;
	const typed = m[2];
	if (!'@scout'.startsWith(typed.toLowerCase()) || typed.toLowerCase() === '@scout') return null;
	return typed;
}

/** Replace the typed start of the mention with "@scout " at the caret. Return the text and the new caret. */
export function completeMention(text: string, caret: number): { text: string; caret: number } {
	const typed = mentionPrefix(text, caret);
	if (typed === null) return { text, caret };
	const start = caret - typed.length;
	const next = text.slice(0, start) + '@scout ' + text.slice(caret).replace(/^ /, '');
	return { text: next, caret: start + 7 };
}

/** The reconnect wait of the event stream: 1, 2, 4 ... 30 seconds. */
export function backoffMs(attempt: number): number {
	return Math.min(30_000, 1000 * 2 ** Math.max(0, Math.min(attempt, 10)));
}
