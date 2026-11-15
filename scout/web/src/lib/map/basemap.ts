// Basemap choice at map start (PLAN.md section 9.1).
// Order: OpenFreeMap Liberty, then the local PMTiles file with the fallback style, then no basemap.
import type { StyleSpecification } from 'maplibre-gl';
import type { BasemapPref } from '../prefs';
import { OPENFREEMAP_STYLE_URL, PROBE_TIMEOUT_MS } from './config';
import { emptyStyle, fallbackStyle } from './fallback-style';
import { localArchive, resetLocalArchive } from './protocols';

export type BasemapKind = 'openfreemap' | 'local' | 'none';

export interface Basemap {
	kind: BasemapKind;
	style: StyleSpecification;
	/** Text for the user when the map does not use the primary basemap. */
	notice: string | null;
}

function withTimeout<T>(work: (signal: AbortSignal) => Promise<T>, ms: number): Promise<T> {
	const ctrl = new AbortController();
	const timer = setTimeout(() => ctrl.abort(), ms);
	return work(ctrl.signal).finally(() => clearTimeout(timer));
}

export async function primaryStyle(): Promise<StyleSpecification | null> {
	try {
		return await withTimeout(async (signal) => {
			const res = await fetch(OPENFREEMAP_STYLE_URL, { signal, credentials: 'omit', referrerPolicy: 'no-referrer' });
			if (!res.ok) return null;
			const style = (await res.json()) as StyleSpecification;
			return style && style.version === 8 && Array.isArray(style.layers) ? style : null;
		}, PROBE_TIMEOUT_MS);
	} catch {
		return null;
	}
}

/** Return true when the app serves a readable PMTiles file. */
export async function localFileReady(origin: string): Promise<boolean> {
	try {
		const header = await withTimeout(
			(signal) =>
				Promise.race([
					localArchive(origin).getHeader(),
					new Promise<never>((_, reject) =>
						signal.addEventListener('abort', () => reject(new Error('The file check timed out.')))
					)
				]),
			PROBE_TIMEOUT_MS
		);
		if (header.specVersion >= 3) return true;
		resetLocalArchive();
		return false;
	} catch {
		// The archive keeps the failed header. Drop it so that the next check fetches the file again.
		resetLocalArchive();
		return false;
	}
}

export async function localBasemap(origin: string, flavor: 'light' | 'dark'): Promise<Basemap | null> {
	if (!(await localFileReady(origin))) return null;
	return {
		kind: 'local',
		style: fallbackStyle(origin, flavor),
		notice: 'The map uses the local basemap file.'
	};
}

export async function chooseBasemap(
	pref: BasemapPref,
	origin: string,
	flavor: 'light' | 'dark'
): Promise<Basemap> {
	if (pref === 'auto') {
		const style = await primaryStyle();
		if (style) return { kind: 'openfreemap', style, notice: null };
	}
	const local = await localBasemap(origin, flavor);
	if (local) {
		if (pref === 'auto') local.notice = 'OpenFreeMap did not answer. The map uses the local basemap file.';
		return local;
	}
	return {
		kind: 'none',
		style: emptyStyle(flavor),
		notice: 'No basemap is available. The listing and campground layers still work.'
	};
}
