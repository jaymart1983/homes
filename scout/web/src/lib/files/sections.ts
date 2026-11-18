// Pure helpers of the File view (round 4). No Svelte import. The unit tests load this module as plain TypeScript.

/** One "## " section of a File text. */
export interface Section {
	heading: string;
	body: string;
}

/** Split a File text at its "## " headings. intro is the text before the first heading. */
export function splitSections(text: string): { intro: string; sections: Section[] } {
	const lines = text.split('\n');
	const intro: string[] = [];
	const sections: Section[] = [];
	let fence = false;
	let current: { heading: string; lines: string[] } | null = null;
	for (const line of lines) {
		if (/^\s*```/.test(line)) fence = !fence;
		const m = !fence ? /^##\s+(.+?)\s*#*\s*$/.exec(line) : null;
		if (m) {
			if (current) sections.push({ heading: current.heading, body: current.lines.join('\n').trim() });
			current = { heading: m[1], lines: [] };
		} else if (current) current.lines.push(line);
		else intro.push(line);
	}
	if (current) sections.push({ heading: current.heading, body: current.lines.join('\n').trim() });
	return { intro: intro.join('\n').trim(), sections };
}

/** The text that the collapsed view shows: the intro, else the first section. */
export function leadText(text: string): string {
	const { intro, sections } = splitSections(text);
	if (intro) return intro;
	return sections.length ? `## ${sections[0].heading}\n\n${sections[0].body}` : '';
}

/** The initials of a name: "Jason Smith" gives "JS", "anna" gives "A". AiR and AiF keep their names. */
export function initials(name: string): string {
	const clean = name.trim();
	if (clean === 'AiR' || clean === 'AiF') return clean;
	const parts = clean.split(/\s+/).filter(Boolean);
	return parts
		.slice(0, 2)
		.map((p) => p[0]!.toUpperCase())
		.join('');
}

/** The author colors of the Notes: two persons, AiR and AiF. */
export const AUTHOR_COLORS = ['#2f6fdb', '#d97706', '#7c3aed', '#059669'] as const;

/** The color of an author. persons: the person ids in a fixed order (the user list). */
export function authorColor(actor: 'user' | 'air' | 'aif', userId: number | null, persons: number[]): string {
	if (actor === 'air') return AUTHOR_COLORS[2];
	if (actor === 'aif') return AUTHOR_COLORS[3];
	const i = userId === null ? -1 : persons.indexOf(userId);
	return AUTHOR_COLORS[i === 1 ? 1 : 0];
}

const PICK_LINE = /^\s*(?:[-*+]|\d+[.)]|\|)\s*.*?\[\[listing:(\d+)\]\]/;
const LISTING_REF = /\[\[listing:(\d+)\]\]/g;

/** Round 4: the listings of a list or a table, one for each line. 3 or more give cards. Else an empty list. */
export function pickIds(text: string, min = 3): number[] {
	const ids: number[] = [];
	for (const line of text.split('\n')) {
		const m = PICK_LINE.exec(line);
		if (m && !ids.includes(Number(m[1]))) ids.push(Number(m[1]));
	}
	return ids.length >= min ? ids : [];
}

/** Each listing that a text names with a [[listing:<id>]] chip, in order, once. */
export function listingIds(text: string): number[] {
	const ids: number[] = [];
	for (const m of text.matchAll(LISTING_REF)) if (!ids.includes(Number(m[1]))) ids.push(Number(m[1]));
	return ids;
}
