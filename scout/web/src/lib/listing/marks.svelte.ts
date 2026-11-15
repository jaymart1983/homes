// Marks of both persons on listings (work package UI-01). The server rules are in scout/scout/core/marks.py.
// The map reads favorites (gold circles) and "not for us" ids (hidden by default).
import { api } from '../api';

export interface Mark {
	entity_type: string;
	entity_id: number;
	user_id: number;
	user_name: string;
	is_favorite: boolean;
	dismissed: boolean;
	visited: boolean;
	want_to_go: boolean;
	rating: number | null;
	via: string;
	updated_at: string;
}

export interface MarkChange {
	is_favorite?: boolean;
	dismissed?: boolean;
	visited?: boolean;
	want_to_go?: boolean;
	rating?: number;
	clear_rating?: boolean;
}

class ListingMarks {
	rows = $state<Mark[]>([]);
	error = $state('');

	favorites = $derived(new Set(this.rows.filter((m) => m.is_favorite).map((m) => m.entity_id)));
	dismissed = $derived(new Set(this.rows.filter((m) => m.dismissed).map((m) => m.entity_id)));

	async load(signal?: AbortSignal): Promise<void> {
		const r = await api<{ marks: Mark[] }>('/api/marks?entity_type=listing', { signal });
		this.rows = r.marks;
	}

	/** Marks of each person on one listing. */
	of(id: number): Mark[] {
		return this.rows.filter((m) => m.entity_id === id);
	}

	/** Change the caller's own marks on one listing. The server answers with the new row. */
	async set(id: number, change: MarkChange): Promise<Mark> {
		const r = await api<{ mark: Mark }>(`/api/marks/listing/${id}`, { method: 'PUT', body: change });
		const m = r.mark;
		this.rows = [...this.rows.filter((x) => !(x.entity_id === id && x.user_id === m.user_id)), m];
		return m;
	}
}

export const listingMarks = new ListingMarks();
