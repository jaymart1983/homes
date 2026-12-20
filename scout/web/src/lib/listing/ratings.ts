// Listing ratings (owner, 2026-11-18): a thumb up or a thumb down with a level from 1 (mild) to 5 (strong).
// The ratings replace "Favorite" and "Not for us". The server keeps is_favorite (up) and dismissed (down)
// in step with the rating (scout/scout/core/marks.py rule 2).
// Plain functions, no Svelte state. The unit tests load this module as plain TypeScript.

/** Who owns a mark row: a person (user), AiR or AiF. */
export type MarkActor = 'user' | 'air' | 'aif';
/** Who rated a listing, for the filter: me, the other person, AiR or AiF. */
export type Rater = 'me' | 'other' | 'air' | 'aif';
/** The direction of a rating. */
export type Thumb = 'up' | 'down';

/** The emoji of each level, mild to strong. Index 0 is level 1. */
export const RATING_EMOJI: Record<Thumb, readonly string[]> = {
	up: ['🙂', '😊', '😄', '😍', '🤩'],
	down: ['😐', '😕', '🙁', '😣', '🤢']
};
/** Short names of each level for the tooltips, mild to strong. */
export const LEVEL_TEXT: Record<Thumb, readonly string[]> = {
	up: ['Like a little', 'Like', 'Like a lot', 'Love it', 'Must see'],
	down: ['Not sure', 'Not keen', 'Dislike', 'Strong dislike', 'No way']
};
/** Raters in the order of the map pill and the filter. */
export const RATERS: Rater[] = ['me', 'other', 'air', 'aif'];
/** At most this many emojis on a map pill. */
export const PILL_MAX_EMOJIS = 2;

/** The fields of a mark row that these functions read. */
export interface RatingRow {
	entity_id: number;
	user_id: number | null;
	user_name: string;
	actor?: MarkActor;
	rating: number | null;
}

/** The actor of a row. A row with no actor field (an older server) is a person. */
export function actorOf(m: { actor?: MarkActor }): MarkActor {
	return m.actor === 'air' || m.actor === 'aif' ? m.actor : 'user';
}

/** True for a valid rating: 1 to 5 (up) or -1 to -5 (down). */
export function isRating(v: unknown): v is number {
	return typeof v === 'number' && Number.isInteger(v) && v !== 0 && v >= -5 && v <= 5;
}

export function thumbOf(rating: number): Thumb {
	return rating > 0 ? 'up' : 'down';
}

/** The signed rating of a thumb and a level 1 to 5. */
export function ratingValue(thumb: Thumb, level: number): number {
	const l = Math.min(5, Math.max(1, Math.round(level)));
	return thumb === 'up' ? l : -l;
}

/** The emoji of a rating. No rating gives an empty text. */
export function emojiOf(rating: number | null | undefined): string {
	if (!isRating(rating)) return '';
	return RATING_EMOJI[thumbOf(rating)][Math.abs(rating) - 1];
}

/** A short label of a rating, for example "Love it 😍". */
export function ratingLabel(rating: number | null | undefined): string {
	if (!isRating(rating)) return 'No rating';
	return `${LEVEL_TEXT[thumbOf(rating)][Math.abs(rating) - 1]} ${emojiOf(rating)}`;
}

function raterOf(m: RatingRow, meId: number | null): Rater {
	const actor = actorOf(m);
	return actor !== 'user' ? actor : m.user_id === meId ? 'me' : 'other';
}

/** Return, for each rated listing, the rating of each rater. meId: the person logged in. */
export function ratedBy(rows: RatingRow[], meId: number | null): Map<number, Map<Rater, number>> {
	const out = new Map<number, Map<Rater, number>>();
	for (const m of rows) {
		if (!isRating(m.rating)) continue;
		const map = out.get(m.entity_id) ?? new Map<Rater, number>();
		map.set(raterOf(m, meId), m.rating);
		out.set(m.entity_id, map);
	}
	return out;
}

/** The rating marks of one listing on the map pill. */
export interface PillRating {
	/** One or two emojis: the persons first (me, then the other). The AI ratings show only with no person rating. */
	emojis: string[];
	/** True when a shown rating is up. The pill draws on top, like a favorite before. */
	up: boolean;
	/** True when only AiR or AiF rated. The emoji gets a small sparkle. */
	ai: boolean;
}

/** Return the pill marks of each rated listing. */
export function pillRatings(rows: RatingRow[], meId: number | null): Map<number, PillRating> {
	const out = new Map<number, PillRating>();
	for (const [id, by] of ratedBy(rows, meId)) {
		const people = (['me', 'other'] as Rater[]).filter((r) => by.has(r));
		const ai = people.length === 0;
		const shown = (ai ? (['air', 'aif'] as Rater[]).filter((r) => by.has(r)) : people).slice(0, PILL_MAX_EMOJIS);
		const values = shown.map((r) => by.get(r)!);
		out.set(id, { emojis: values.map(emojiOf), up: values.some((v) => v > 0), ai });
	}
	return out;
}

/** The ids of the listings that a person rated down. When meId is passed, only that user's own down-ratings hide listings. */
export function downByPerson(rows: RatingRow[], meId?: number | null): Set<number> {
	return new Set(
		rows
			.filter(
				(m) =>
					actorOf(m) === 'user' &&
					isRating(m.rating) &&
					m.rating < 0 &&
					(meId === undefined || meId === null || m.user_id === meId)
			)
			.map((m) => m.entity_id)
	);
}

/** The ids of the listings that only AiR or AiF rated up. */
export function aiOnlyUp(rows: RatingRow[]): Set<number> {
	const person = new Set<number>();
	const ai = new Set<number>();
	for (const m of rows) {
		if (!isRating(m.rating) || m.rating < 0) continue;
		(actorOf(m) === 'user' ? person : ai).add(m.entity_id);
	}
	return new Set([...ai].filter((id) => !person.has(id)));
}

/** Who rated one listing and how, for example ["Anna 😍", "AiF 🙂"]. The person logged in is left out. */
export function otherRatings(rows: RatingRow[], id: number, meId: number | null): { name: string; rating: number; ai: boolean }[] {
	return rows
		.filter((m) => m.entity_id === id && isRating(m.rating) && !(actorOf(m) === 'user' && m.user_id === meId))
		.map((m) => ({ name: m.user_name, rating: m.rating as number, ai: actorOf(m) !== 'user' }));
}

/** The rating badge of a listing thumbnail (owner, 2026-11-18): the emojis of the map pill and a tooltip. */
export interface RatingBadge {
	/** One or two emojis, by the rule of the map pill (pillRatings). */
	emojis: string[];
	/** True when only AiR or AiF rated. The badge gets a small sparkle. */
	ai: boolean;
	/** Who rated and the level, for example "Jay: 😍 love it · AiF: 🙂 like". The persons come first. */
	title: string;
}

/** Return the rating badge of one listing, or null when nobody rated it. */
export function ratingBadge(rows: RatingRow[], id: number, meId: number | null): RatingBadge | null {
	const mine = rows.filter((m) => m.entity_id === id && isRating(m.rating));
	if (!mine.length) return null;
	const pill = pillRatings(mine, meId).get(id);
	if (!pill) return null;
	const order: Record<Rater, number> = { me: 0, other: 1, air: 2, aif: 3 };
	const title = [...mine]
		.sort((a, b) => order[raterOf(a, meId)] - order[raterOf(b, meId)])
		.map((m) => {
			const r = m.rating as number;
			return `${m.user_name}: ${emojiOf(r)} ${LEVEL_TEXT[thumbOf(r)][Math.abs(r) - 1].toLowerCase()}`;
		})
		.join(' · ');
	return { emojis: pill.emojis, ai: pill.ai, title };
}
