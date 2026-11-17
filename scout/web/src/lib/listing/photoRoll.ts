// Index rules of the photo roll page /listing/<id>/photos?i=<index>.
// The index is the position in the list of proxy photos (Gallery.svelte and the photo roll page use the same list).
// The arrows and the arrow keys wrap: the next photo after the last photo is the first photo.

/** Read the query value i. A missing or bad value gives 0. A value past the end gives the last photo. */
export function parseIndex(value: string | null | undefined, total: number): number {
	if (total <= 0) return 0;
	const n = value && /^[0-9]{1,6}$/.test(value) ? Number(value) : 0;
	return Math.min(n, total - 1);
}

/** Move the index by delta. The index wraps at the two ends. */
export function stepIndex(index: number, delta: number, total: number): number {
	if (total <= 0) return 0;
	return (((index + delta) % total) + total) % total;
}

/** Return the step for a key, or 0 when the key does not move the roll. */
export function keyStep(key: string): number {
	if (key === 'ArrowRight') return 1;
	if (key === 'ArrowLeft') return -1;
	return 0;
}

/** Return the query text of the photo roll page for one index. */
export function rollQuery(index: number): string {
	return `?i=${Math.max(0, Math.floor(index))}`;
}

function text(v: unknown): string {
	return v === null || v === undefined || v === '' ? '' : String(v);
}

const STATUS_TEXT: Record<string, string> = {
	active: 'Active',
	coming_soon: 'Coming soon',
	pending: 'Pending',
	off_market: 'Off market',
	sold: 'Sold',
	unknown: 'Status unknown'
};

/** Return the status label of a listing. An unknown code gives the code. */
export function statusText(v: unknown): string {
	const code = text(v);
	return STATUS_TEXT[code] ?? code;
}

/** Return the address of a listing as one line of plain text. */
export function addressLine(l: Record<string, unknown>): string {
	const zip = [text(l.state), text(l.postal_code)].filter(Boolean).join(' ');
	return [text(l.address_line), l.unit ? `Unit ${text(l.unit)}` : '', text(l.city), zip].filter(Boolean).join(', ');
}
