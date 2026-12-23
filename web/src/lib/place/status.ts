// Open status of a place on the place card (work package UI-02).
// The API is GET and POST /api/places/{id}/status (work package AI-10, scout/scout/core/place_status.py).
// The card shows the status, its reason with a date, each vote, and "Mark closed" and "Mark open".
// Example reason lines (subsystem-area-intel.md 6.6): "Closed: OSM mark 2025-11-21", "Open: Overture signals 2026-10-13".

export type PlaceStatus = 'open' | 'closed' | 'unknown';

export interface PersonVote {
	status: 'open' | 'closed';
	by: string | null;
	by_name: string | null;
	by_me: boolean;
	at: string | null;
}

export interface StatusPayload {
	place_id: number;
	status: PlaceStatus;
	reason: string;
	reason_text: string;
	votes: {
		person: PersonVote | null;
		osm: { status: 'open' | 'closed'; at: string | null } | null;
		foursquare: { date_closed: string | null } | null;
		overture: { status: string; source: string | null; at: string | null } | null;
	};
	changed?: boolean;
	change_set_id?: number | null;
	/** The location check (./location.ts). Read it with readLocation(). */
	location?: unknown;
}

export const STATUS_LABEL: Record<PlaceStatus, string> = { open: 'Open', closed: 'Closed', unknown: 'Status unknown' };

export function isStatus(v: unknown): v is PlaceStatus {
	return v === 'open' || v === 'closed' || v === 'unknown';
}

function day(v: unknown): string {
	return typeof v === 'string' && v.length >= 10 ? v.slice(0, 10) : '';
}

function on(v: unknown): string {
	const d = day(v);
	return d ? ` ${d}` : '';
}

/** "Overture-signals" gives "Overture signals". A missing source gives "Overture". */
export function overtureLabel(src: unknown): string {
	const t = typeof src === 'string' ? src.trim() : '';
	if (!t || t.toLowerCase() === 'overture') return 'Overture';
	if (t.toLowerCase().startsWith('overture-')) return `Overture ${t.slice('overture-'.length)}`;
	return `Overture (${t})`;
}

function personName(p: PersonVote): string {
	if (p.by_me) return 'you';
	return p.by_name || p.by || 'a person';
}

/** Return the short reason line with the date of the deciding vote. */
export function reasonLine(s: StatusPayload): string {
	const v = s.votes;
	const label = STATUS_LABEL[s.status] ?? 'Status unknown';
	switch (s.reason) {
		case 'person':
			return v.person ? `${label}: marked by ${personName(v.person)}${on(v.person.at)}` : `${label}: marked by a person`;
		case 'osm_closed':
			return `Closed: OSM mark${on(v.osm?.at)}`;
		case 'foursquare_closed':
			return `Closed: Foursquare closed date${on(v.foursquare?.date_closed)}`;
		case 'overture_closed':
			return `Closed: ${overtureLabel(v.overture?.source)}${on(v.overture?.at)}`;
		case 'overture_open':
			return `Open: ${overtureLabel(v.overture?.source)}${on(v.overture?.at)}`;
		case 'overture_temporarily_closed':
			return `Open: ${overtureLabel(v.overture?.source)} says temporarily closed${on(v.overture?.at)}`;
		case 'osm_open':
			return `Open: OSM tag${on(v.osm?.at)}`;
		case 'overture_gone':
			return `Unknown: Overture no longer lists the place${on(v.overture?.at)}`;
		case 'no_vote':
			return 'Unknown: no source gives a status';
		default:
			return s.reason_text || label;
	}
}

export interface VoteLine {
	key: string;
	text: string;
}

/** Return one line for each vote, so that a person can see a conflict between the sources. */
export function voteLines(s: StatusPayload): VoteLine[] {
	const v = s.votes;
	const out: VoteLine[] = [];
	if (v.person) out.push({ key: 'person', text: `Person: ${v.person.status}, by ${personName(v.person)}${on(v.person.at)}` });
	if (v.osm) out.push({ key: 'osm', text: `OpenStreetMap: ${v.osm.status}${on(v.osm.at)}` });
	if (v.foursquare) out.push({ key: 'foursquare', text: `Foursquare: closed${on(v.foursquare.date_closed)}` });
	if (v.overture) {
		const st = v.overture.status.replace(/_/g, ' ');
		out.push({ key: 'overture', text: `${overtureLabel(v.overture.source)}: ${st}${on(v.overture.at)}` });
	}
	return out;
}
