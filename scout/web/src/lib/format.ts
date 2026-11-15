// Text formats for the views. Each function returns plain text. No function returns HTML.

const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });
const num = new Intl.NumberFormat('en-US');

export function price(v: unknown): string {
	return typeof v === 'number' && Number.isFinite(v) ? usd.format(v) : 'Price unknown';
}

export function count(v: unknown, unit: string): string | null {
	return typeof v === 'number' && Number.isFinite(v) ? `${num.format(v)} ${unit}` : null;
}

export function date(v: unknown): string | null {
	if (typeof v !== 'string' || !v) return null;
	const d = new Date(v);
	return Number.isNaN(d.getTime()) ? v : d.toLocaleDateString('en-US', { year: 'numeric', month: 'short', day: 'numeric' });
}

/** Text of one explorer cell (E-9). A URL stays text. The grid never makes a link or an image from it. */
export function cellText(v: unknown): string {
	if (v === null || v === undefined) return '';
	if (typeof v === 'object') return JSON.stringify(v);
	return String(v);
}
