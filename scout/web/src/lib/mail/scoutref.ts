// Read a pasted Scout link (work package M9). This module is pure: it imports no app module.
export type RefEntity = 'listing' | 'place' | 'event';

const PATHS: Record<string, RefEntity> = { l: 'listing', p: 'place', e: 'event' };

/**
 * Read a Scout link or a short form and return the row that it names.
 * Accepted: a Scout address with /l/<id>, /p/<id> or /e/<id>, a map address with ?listing=<id>,
 * and the short forms "listing 12", "place 12" and "event 12".
 */
export function parseScoutRef(text: string): { type: RefEntity; id: number } | null {
	const value = text.trim();
	if (!value || value.length > 300) return null;
	const short = /^(listing|place|event)\s*#?\s*([1-9][0-9]{0,15})$/i.exec(value);
	if (short) return { type: short[1].toLowerCase() as RefEntity, id: Number(short[2]) };
	const path = /(?:^|\/)([lpe])\/([1-9][0-9]{0,15})(?:[/?#]|$)/.exec(value);
	if (path) return { type: PATHS[path[1]], id: Number(path[2]) };
	const query = /[?&]listing=([1-9][0-9]{0,15})(?:[&#]|$)/.exec(value);
	if (query) return { type: 'listing', id: Number(query[1]) };
	return null;
}
