// MapLibre protocols: pmtiles:// for the fallback file and scoutfont:// for the fallback glyphs.
import { addProtocol } from 'maplibre-gl';
import { PMTiles, Protocol } from 'pmtiles';
import { FONT_PATH, FONT_PROTOCOL, FONT_RANGES, FONT_STACKS, PMTILES_PATH } from './config';

let protocol: Protocol | null = null;
let archive: PMTiles | null = null;

/** Parse "scoutfont://Noto Sans Regular,Other/0-255". Return the first known font and the range. */
export function parseFontUrl(url: string): { font: string | null; range: string } {
	const rest = url.slice(FONT_PROTOCOL.length + 3);
	const cut = rest.lastIndexOf('/');
	const stack = decodeURIComponent(rest.slice(0, cut));
	const range = decodeURIComponent(rest.slice(cut + 1)).replace(/\.pbf$/, '');
	const font = stack.split(',').map((f) => f.trim()).find((f) => FONT_STACKS.has(f)) ?? null;
	return { font, range };
}

/** Return the app URL of a glyph range, or null when the app has no file for it. */
export function fontFileUrl(url: string): string | null {
	const { font, range } = parseFontUrl(url);
	const fallbackFont = font ?? 'Noto Sans Regular';
	if (!FONT_RANGES.has(range)) return null;
	return `${FONT_PATH}/${encodeURIComponent(fallbackFont)}/${range}.pbf`;
}

export function registerProtocols(): void {
	if (protocol) return;
	protocol = new Protocol({ metadata: true });
	addProtocol('pmtiles', protocol.tile);
	addProtocol(FONT_PROTOCOL, async (params, abort) => {
		const file = fontFileUrl(params.url);
		// An empty buffer is a valid glyph set with no glyphs. The label then skips those characters.
		if (!file) return { data: new ArrayBuffer(0) };
		const res = await fetch(file, { signal: abort.signal, credentials: 'same-origin' });
		const type = res.headers.get('content-type') ?? '';
		if (!res.ok || type.includes('text/html')) return { data: new ArrayBuffer(0) };
		return { data: await res.arrayBuffer() };
	});
}

/** Return the PMTiles archive of the app. The protocol shares the archive and its header cache. */
export function localArchive(origin: string): PMTiles {
	registerProtocols();
	if (!archive) {
		archive = new PMTiles(`${origin}${PMTILES_PATH}`);
		protocol!.add(archive);
	}
	return archive;
}

/**
 * Drop the PMTiles archive of the app.
 * The pmtiles header cache keeps a failed header fetch until the page reloads.
 * Call this function after a failed check. The next localArchive() call then makes a new archive,
 * and protocol.add() replaces the old entry of the protocol.
 */
export function resetLocalArchive(): void {
	archive = null;
}
