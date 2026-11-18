// API calls of the place and event layers (work package UI-02). Each request goes to the app origin only.
import { api } from '../api';
import type { FeatureCollection } from '../map/layers';
import { windowQuery, type EventWindow } from './dates';
import type { StatusPayload } from './status';

export interface PlaceCategory {
	key: string;
	label: string;
	layer_group: 'daily_life' | 'outdoors' | 'events';
	icon: string;
	sort: number;
	count: number;
	open_count: number;
	closed_count: number;
}

export interface Occurrence {
	id: number;
	starts_at: string;
	ends_at: string | null;
	status: string;
}

export interface EventDetail {
	id: number;
	title: string;
	category: string;
	starts_at: string;
	ends_at: string | null;
	all_day: boolean;
	tz: string;
	status: 'scheduled' | 'cancelled' | 'postponed';
	review_state: 'accepted' | 'unreviewed';
	url: string | null;
	ticket_urls: string[];
	description: string | null;
	venue: string | null;
	venue_place_id: number | null;
	venue_address: string | null;
	venue_city: string | null;
	venue_state: string | null;
	lat: number | null;
	lon: number | null;
	source: string;
	attribution: string | null;
	occurrences: Occurrence[];
}

/** One event pin (one series) under a tap. */
export interface EventPin {
	id: number;
	title: string;
	starts_at: string;
	all_day: boolean;
	tz: string;
	count: number;
	venue: string | null;
	status: string;
}

/** Read the event pins from the map feature properties. The map gives each value as it was sent. */
export function eventPins(props: Record<string, unknown>[]): EventPin[] {
	const s = (v: unknown) => (typeof v === 'string' ? v : '');
	return props
		.map((p) => ({
			id: Number(p.id),
			title: s(p.title) || 'Event',
			starts_at: s(p.starts_at),
			all_day: p.all_day === true,
			tz: s(p.tz) || 'America/Denver',
			count: Number(p.count) || 1,
			venue: s(p.venue) || null,
			status: s(p.status) || 'scheduled'
		}))
		.filter((p) => Number.isInteger(p.id) && p.id > 0)
		.sort((a, b) => a.starts_at.localeCompare(b.starts_at));
}

export function loadCategories(signal?: AbortSignal): Promise<{ categories: PlaceCategory[] }> {
	return api('/api/place-categories', { signal });
}

export function loadPlaces(category: string, signal?: AbortSignal): Promise<FeatureCollection> {
	return api(`/api/places.geojson?category=${encodeURIComponent(category)}`, { signal });
}

export function loadEvents(w: EventWindow, signal?: AbortSignal): Promise<FeatureCollection> {
	return api(`/api/events.geojson?${windowQuery(w)}`, { signal });
}

export function loadEvent(id: number, signal?: AbortSignal): Promise<EventDetail> {
	return api(`/api/events/${id}`, { signal });
}

export function loadStatus(placeId: number, signal?: AbortSignal): Promise<StatusPayload> {
	return api(`/api/places/${placeId}/status`, { signal });
}

/** Write the vote of the person: "open", "closed", or null to clear the vote. */
export function sendVote(placeId: number, status: 'open' | 'closed' | null): Promise<StatusPayload> {
	return api(`/api/places/${placeId}/status`, { method: 'POST', body: { status } });
}

/** "Wrong location" (and "Hide" of the unverified note): hide the place for both persons. */
export function reportWrongLocation(placeId: number): Promise<StatusPayload> {
	return api(`/api/places/${placeId}/location`, { method: 'POST' });
}

/** Undo one "Wrong location" report. */
export function undoWrongLocation(placeId: number, changeSetId: number): Promise<StatusPayload> {
	return api(`/api/places/${placeId}/location/undo`, { method: 'POST', body: { change_set_id: changeSetId } });
}

/** The place card opened: ask for its photos. The server starts a search only when none is fresh. */
export function openPhotos(placeId: number, signal?: AbortSignal): Promise<unknown> {
	return api(`/api/places/${placeId}/photos`, { method: 'POST', signal });
}

/** Read the photo state of the card again (while a load waits). */
export function loadPhotos(placeId: number, signal?: AbortSignal): Promise<unknown> {
	return api(`/api/places/${placeId}/photos`, { signal });
}

/** An arrow moved to photo index: ask the server to load it. */
export function askPhoto(placeId: number, index: number, signal?: AbortSignal): Promise<unknown> {
	return api(`/api/places/${placeId}/photos/${index}`, { method: 'POST', signal });
}
