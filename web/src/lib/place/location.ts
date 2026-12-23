// Location check of a place (scout/scout/core/location_check.py, branch place-quality).
// The card shows "Location unverified" with "Hide" for the class suspect, a small "Wrong location" action,
// and "Undo" after a report. Both buttons send POST /api/places/{id}/location. The report hides the place
// for both persons and writes the person vote "closed". Undo is POST /api/places/{id}/location/undo.
// The map hides the class suspect unless the person turns on "Show unverified places".

export type LocationClass = 'verified' | 'moved' | 'suspect' | 'unknown' | 'reported';

export interface LocationInfo {
	class: LocationClass | null;
	reason: string | null;
	hidden: boolean;
	report_change_set_id: number | null;
}

const CLASSES: readonly string[] = ['verified', 'moved', 'suspect', 'unknown', 'reported'];

export const UNVERIFIED_NOTE = 'Location unverified';

/** Tooltip text of each reason code. The page shows the short note only. */
const REASON_TITLE: Record<string, string> = {
	'google-name-far': 'Google finds this name only farther away than 200 m.',
	'address-unparseable': 'One source only, and its address is not a street address.',
	'address-elsewhere': 'One source only, and its street address is somewhere else.',
	'zip-mismatch': 'One source only, and its ZIP code is not the ZIP code of the point.',
	'address-point': 'The point moved to the official address point of its street address.'
};

export function readLocation(raw: unknown): LocationInfo {
	const r = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
	const cls = typeof r.class === 'string' && CLASSES.includes(r.class) ? (r.class as LocationClass) : null;
	const cs = Number(r.report_change_set_id);
	return {
		class: cls,
		reason: typeof r.reason === 'string' ? r.reason : null,
		hidden: r.hidden === true,
		report_change_set_id: Number.isInteger(cs) && cs > 0 ? cs : null
	};
}

export interface LocationView {
	/** The short note, or null. */
	note: string | null;
	/** Tooltip of the note. */
	title: string;
	/** "Hide" next to the note. */
	hide: boolean;
	/** The small "Wrong location" action. */
	report: boolean;
	/** "Undo" of the report of this place. */
	undo: boolean;
}

export function locationView(loc: LocationInfo | null): LocationView {
	if (!loc) return { note: null, title: '', hide: false, report: false, undo: false };
	if (loc.class === 'reported' || loc.hidden) {
		return { note: 'Hidden: wrong location', title: 'Hidden for both of you.', hide: false, report: false, undo: loc.report_change_set_id !== null };
	}
	if (loc.class === 'suspect') {
		return { note: UNVERIFIED_NOTE, title: REASON_TITLE[loc.reason ?? ''] ?? 'One source only. The point can be wrong.', hide: true, report: false, undo: false };
	}
	return { note: null, title: '', hide: false, report: true, undo: false };
}

/**
 * True when the map hides the place by default. The server sets "unverified" from the setting
 * places.show_unverified. An older answer with no flag hides the class suspect only.
 */
export function isUnverified(props: Record<string, unknown> | null | undefined): boolean {
	if (typeof props?.unverified === 'boolean') return props.unverified;
	return props?.location_class === 'suspect';
}
