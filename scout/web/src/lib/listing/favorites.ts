// Who favorited a listing (round 4): the two persons, AiR and AiF. Plain functions, no Svelte state.
// The unit tests load this module as plain TypeScript.

/** Who owns a mark row: a person (user), AiR or AiF. */
export type MarkActor = 'user' | 'air' | 'aif';
/** The choices of the "Favorited by" filter. other: the other person. */
export type FavoritedBy = 'me' | 'other' | 'air' | 'aif';

/** The fields of a mark row that these functions read. */
export interface FavoriteRow {
	entity_id: number;
	user_id: number | null;
	user_name: string;
	actor?: MarkActor;
	is_favorite: boolean;
}


/** The actor of a row. A row with no actor field (an older server) is a person. */
export function actorOf(m: FavoriteRow): MarkActor {
	return m.actor === 'air' || m.actor === 'aif' ? m.actor : 'user';
}

/** Return the ids of the listings that only AiR or AiF favorited. */
export function aiOnlyFavorites(rows: FavoriteRow[]): Set<number> {
	const person = new Set<number>();
	const ai = new Set<number>();
	for (const m of rows) {
		if (!m.is_favorite) continue;
		(actorOf(m) === 'user' ? person : ai).add(m.entity_id);
	}
	return new Set([...ai].filter((id) => !person.has(id)));
}

/** Return, for each favorite listing, who favorited it: me, other, air or aif. meId: the person logged in. */
export function favoritedBy(rows: FavoriteRow[], meId: number | null): Map<number, Set<FavoritedBy>> {
	const out = new Map<number, Set<FavoritedBy>>();
	for (const m of rows) {
		if (!m.is_favorite) continue;
		const actor = actorOf(m);
		const who: FavoritedBy = actor !== 'user' ? actor : m.user_id === meId ? 'me' : 'other';
		const set = out.get(m.entity_id) ?? new Set<FavoritedBy>();
		set.add(who);
		out.set(m.entity_id, set);
	}
	return out;
}

/** The names of who favorited one listing, for example "Jason, AiF". */
export function favoriteNames(rows: FavoriteRow[], id: number): string[] {
	return rows.filter((m) => m.entity_id === id && m.is_favorite).map((m) => m.user_name);
}
