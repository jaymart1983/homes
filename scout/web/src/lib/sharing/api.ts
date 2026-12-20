// Sharing & collaboration API helpers (scout/scout/api/sharing.py).
import { api } from '../api';

export type ShareScope = 'all' | 'mine' | 'shared';
export type SharePermission = 'view' | 'edit';
export type ShareItemType = 'file' | 'saved_search' | 'saved_area' | 'listing_mark' | 'mortgage';

export interface SharePerson {
	id: number;
	display_name: string;
	email: string | null;
	username: string;
}

export interface AccountShareRow {
	id: number;
	user_id: number;
	display_name: string;
	email: string | null;
	username: string;
	permission: SharePermission;
	created_at: string;
	updated_at: string;
}

export interface ItemShareRow {
	id: number;
	item_type: ShareItemType;
	item_id: number;
	user_id: number;
	display_name: string;
	email: string | null;
	username: string;
	permission: SharePermission;
	created_at: string;
	updated_at: string;
}

export async function listSharePeople(): Promise<SharePerson[]> {
	return (await api<{ people: SharePerson[] }>('/api/sharing/people')).people;
}

export function listAccountShares(): Promise<{ outgoing: AccountShareRow[]; incoming: AccountShareRow[] }> {
	return api<{ outgoing: AccountShareRow[]; incoming: AccountShareRow[] }>('/api/sharing/account');
}

export function upsertAccountShare(userId: number, permission: SharePermission): Promise<unknown> {
	return api('/api/sharing/account', {
		method: 'POST',
		body: { user_id: userId, permission }
	});
}

export function revokeOutgoingAccountShare(targetUserId: number): Promise<unknown> {
	return api(`/api/sharing/account/${targetUserId}`, { method: 'DELETE' });
}

export function leaveIncomingAccountShare(ownerUserId: number): Promise<unknown> {
	return api(`/api/sharing/account/incoming/${ownerUserId}`, { method: 'DELETE' });
}

export function listItemShares(
	itemType: ShareItemType,
	itemId: number
): Promise<{ outgoing: ItemShareRow[]; incoming: ItemShareRow[] }> {
	return api<{ outgoing: ItemShareRow[]; incoming: ItemShareRow[] }>(
		`/api/sharing/items?item_type=${encodeURIComponent(itemType)}&item_id=${encodeURIComponent(String(itemId))}`
	);
}

export function upsertItemShare(
	userId: number,
	itemType: ShareItemType,
	itemId: number,
	permission: SharePermission
): Promise<unknown> {
	return api('/api/sharing/items', {
		method: 'POST',
		body: { user_id: userId, item_type: itemType, item_id: itemId, permission }
	});
}

export function removeItemShare(shareId: number): Promise<unknown> {
	return api(`/api/sharing/items/${shareId}`, { method: 'DELETE' });
}
