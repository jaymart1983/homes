// Marks of both persons, AiR and AiF on listings (work package UI-01, ratings 2026-11-18).
// The server rules are in scout/scout/core/marks.py. A rating is 1 to 5 (thumb up) or -1 to -5 (thumb down).
// The map reads the ratings (emojis on the price pills) and the listings that a person rated down
// (hidden by default, like "not for us" before).
import { api } from '../api';
import { session } from '../session.svelte';
import { aiOnlyUp, downByPerson, pillRatings, ratedBy, type MarkActor, type PillRating } from './ratings';

export { actorOf, ratedBy, type MarkActor, type PillRating, type Rater } from './ratings';
/** The map page reads the raters of each listing under this old name. */
export const favoritedBy = ratedBy;

export interface Mark {
	entity_type: string;
	entity_id: number;
	/** Null for a row of AiR or AiF. */
	user_id: number | null;
	user_name: string;
	actor?: MarkActor;
	/** True for an up rating. The server keeps it in step with the rating. */
	is_favorite: boolean;
	/** True for a down rating. */
	dismissed: boolean;
	want_to_go: boolean;
	/** 1 to 5: thumb up with that level. -1 to -5: thumb down. Null: no rating. */
	rating: number | null;
	via: string;
	updated_at: string;
}

/** A rating change: a new rating, or clear_rating. */
export type MarkChange = { rating: number } | { clear_rating: true };

class ListingMarks {
	rows = $state<Mark[]>([]);
	error = $state('');

	/** The rating marks of each rated listing for the map pills. */
	ratings = $derived<ReadonlyMap<number, PillRating>>(pillRatings(this.rows, session.user?.id ?? null));
	/** The map page passes this to the pills under the old name. */
	get favorites(): ReadonlyMap<number, PillRating> {
		return this.ratings;
	}
	/** Listings that only AiR or AiF rated up. */
	aiOnly = $derived(aiOnlyUp(this.rows));
	/** Listings that the signed-in user rated down. The map hides them unless the filter includes them. */
	dismissed = $derived(downByPerson(this.rows, session.user?.id ?? null));

	async load(signal?: AbortSignal): Promise<void> {
		const r = await api<{ marks: Mark[] }>('/api/marks?entity_type=listing', { signal });
		this.rows = r.marks;
	}

	/** Marks of each person, AiR and AiF on one listing. */
	of(id: number): Mark[] {
		return this.rows.filter((m) => m.entity_id === id);
	}

	/** Change the caller's own rating on one listing. The server answers with the new row. */
	async set(id: number, change: MarkChange): Promise<Mark> {
		const r = await api<{ mark: Mark }>(`/api/marks/listing/${id}`, { method: 'PUT', body: change });
		const m = r.mark;
		this.rows = [...this.rows.filter((x) => !(x.entity_id === id && x.user_id === m.user_id && (x.actor ?? 'user') === (m.actor ?? 'user'))), m];
		return m;
	}
}

export const listingMarks = new ListingMarks();
