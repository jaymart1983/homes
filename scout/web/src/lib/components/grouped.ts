// A number field with thousands separators (owner, 2026-11-18): "700000" shows as "700,000" while the person types.
// The caret stays after the same digit. No Svelte import. The unit tests load this module as plain TypeScript.

/** Format digits with commas: "1234567" gives "1,234,567". Leading zeros go away. */
export function groupDigits(digits: string): string {
	const clean = digits.replace(/\D/g, '').replace(/^0+(?=\d)/, '');
	return clean.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

/**
 * Reformat a typed text and move the caret. caret: the caret position in the typed text.
 * Return the new text and the caret after the same count of digits.
 */
export function regroup(text: string, caret: number): { text: string; caret: number } {
	const before = text.slice(0, caret).replace(/\D/g, '').replace(/^0+(?=\d)/, '').length;
	const out = groupDigits(text);
	let seen = 0;
	let at = 0;
	while (at < out.length && seen < before) {
		if (/\d/.test(out[at])) seen++;
		at++;
	}
	return { text: out, caret: before === 0 ? 0 : at };
}

/** Read a grouped text as a number. An empty text gives null. */
export function parseGrouped(text: string): number | null {
	const digits = text.replace(/\D/g, '');
	if (!digits) return null;
	const n = Number(digits);
	return Number.isFinite(n) ? n : null;
}
