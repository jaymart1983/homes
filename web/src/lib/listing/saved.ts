// Saved searches (scout/scout/core/saved_search.py). The notify value says how a person hears about new matches.
import { api } from '../api';
import { serverFilters, type ListingFilters } from './filters';

export type Notify = 'none' | 'feed' | 'push';

export const NOTIFY_CHOICES: { id: Notify; label: string }[] = [
	{ id: 'feed', label: 'Show new matches in the Feed' },
	{ id: 'push', label: 'Feed and a push message' },
	{ id: 'none', label: 'No notice' }
];

export interface SavedSearch {
	id: number;
	user_id: number;
	user_name: string;
	name: string;
	filters: Record<string, unknown>;
	notify: Notify | 'mail';
	created_via: string;
	created_at: string;
	updated_at: string;
	mine: boolean;
}

export async function listSaved(signal?: AbortSignal): Promise<SavedSearch[]> {
	return (await api<{ saved_searches: SavedSearch[] }>('/api/saved-searches', { signal })).saved_searches;
}

export async function createSaved(name: string, filters: ListingFilters, notify: Notify): Promise<SavedSearch> {
	const r = await api<{ saved_search: SavedSearch }>('/api/saved-searches', { method: 'POST', body: { name, filters: serverFilters(filters), notify } });
	return r.saved_search;
}

export async function updateSaved(id: number, name: string, filters: ListingFilters, notify: Notify): Promise<SavedSearch> {
	const r = await api<{ saved_search: SavedSearch }>(`/api/saved-searches/${id}`, { method: 'PUT', body: { name, filters: serverFilters(filters), notify } });
	return r.saved_search;
}

export async function deleteSaved(id: number): Promise<void> {
	await api(`/api/saved-searches/${id}`, { method: 'DELETE' });
}
