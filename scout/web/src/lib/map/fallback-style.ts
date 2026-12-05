// Fallback basemap style for the Protomaps PMTiles file (research/map-ui.md, Verification note 3).
// The Liberty style uses the OpenMapTiles schema. It cannot draw the Protomaps file.
// This style uses the Protomaps layers, the app fonts (scoutfont protocol) and the app sprites.
import { layers, namedFlavor } from '@protomaps/basemaps';
import type { StyleSpecification } from 'maplibre-gl';
import { FONT_PROTOCOL, PMTILES_PATH, SPRITE_PATH } from './config';

export const FALLBACK_SOURCE = 'protomaps';

export function pmtilesUrl(origin: string): string {
	return `pmtiles://${origin}${PMTILES_PATH}`;
}

export function fallbackStyle(origin: string, flavor: 'light' | 'dark'): StyleSpecification {
	return {
		version: 8,
		name: `Scout fallback (${flavor})`,
		glyphs: `${FONT_PROTOCOL}://{fontstack}/{range}`,
		sprite: `${origin}${SPRITE_PATH}/${flavor}`,
		sources: {
			[FALLBACK_SOURCE]: {
				type: 'vector',
				url: pmtilesUrl(origin),
				attribution: '© OpenStreetMap contributors, Protomaps'
			}
		},
		layers: layers(FALLBACK_SOURCE, namedFlavor(flavor), { lang: 'en' })
	} as StyleSpecification;
}

/** A style with no basemap. The map uses it when no basemap source answers. */
export function emptyStyle(flavor: 'light' | 'dark'): StyleSpecification {
	return {
		version: 8,
		name: 'Scout no basemap',
		glyphs: `${FONT_PROTOCOL}://{fontstack}/{range}`,
		sources: {},
		layers: [
			{
				id: 'background',
				type: 'background',
				paint: { 'background-color': flavor === 'dark' ? '#1e2125' : '#e9e6df' }
			}
		]
	};
}
