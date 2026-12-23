// Map constants (PLAN.md section 9.1, research/map-ui.md section 10.1).

/** Primary basemap: OpenFreeMap Liberty. The CSP connect-src permits this host only. */
export const OPENFREEMAP_HOST = 'tiles.openfreemap.org';
export const OPENFREEMAP_STYLE_URL = `https://${OPENFREEMAP_HOST}/styles/liberty`;

/** Fallback basemap: the Protomaps PMTiles file (owner action 0.16), served by the app. */
export const PMTILES_PATH = '/tiles/ut_id.pmtiles';

/** Fonts and sprites of the fallback style, in scout/web/static/map/. */
export const FONT_PROTOCOL = 'scoutfont';
export const FONT_PATH = '/map/fonts';
export const SPRITE_PATH = '/map/sprites';
/** Glyph ranges in static/map/fonts. Other ranges get an empty glyph set (no request). */
export const FONT_RANGES = new Set(['0-255', '256-511', '8192-8447']);
export const FONT_STACKS = new Set(['Noto Sans Regular', 'Noto Sans Medium', 'Noto Sans Italic']);

/** Time limit for the style check and the file check at map start. */
export const PROBE_TIMEOUT_MS = 6000;
/** Tile errors from the primary host in this window make the map change to the fallback. */
export const FAILOVER_ERRORS = 3;
export const FAILOVER_WINDOW_MS = 30000;
/** Time to wait for webglcontextrestored before the map is made again. */
export const CONTEXT_RESTORE_WAIT_MS = 1500;

/** Legacy listing rows come from the v1 database (PLAN.md section 12.3). */
export const LEGACY_NOTE = 'data from before 2026-11-03';

export interface Region {
	id: 'utah' | 'boise';
	label: string;
	center: [number, number];
	zoom: number;
}

export const REGIONS: Region[] = [
	{ id: 'utah', label: 'Utah', center: [-111.89, 40.62], zoom: 9.3 },
	{ id: 'boise', label: 'Boise', center: [-116.24, 43.6], zoom: 10 }
];

/** The PMTiles extract covers this box. The map does not go far outside it. */
export const EXTRACT_BOUNDS: [[number, number], [number, number]] = [
	[-117.3, 36.9],
	[-109.0, 49.1]
];
