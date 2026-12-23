// The look of a File tile (owner, 2026-11-18): a color and a pattern that come from the File id.
// The same id always gives the same look. Ids next to each other get a different hue and a different pattern.
// patterns.css draws each pattern with the CSS variables --h (hue), so the light and the dark theme both work.
// No Svelte import. The unit tests load this module as plain TypeScript.

/** The tile size in pixels. Only the left part (TILE_PEEK) shows at the right edge of the map. */
export const TILE_W = 300;
export const TILE_H = 204;
export const TILE_PEEK = 72;
/** A half-pulled tile (its File holds the selected listing) shows this much more than the peek. */
export const TILE_HALF = (TILE_W - TILE_PEEK) / 2;

export const PATTERNS = ['stripes', 'dots', 'grid', 'waves', 'chevrons', 'checks', 'hatch', 'rings', 'bars', 'diamonds'] as const;
export type Pattern = (typeof PATTERNS)[number];

export interface TileLook {
	/** The hue in degrees, 0 to 359. */
	hue: number;
	pattern: Pattern;
}

/** The golden angle spreads the hues of ids 1, 2, 3 and so on far apart. */
const GOLDEN = 137.508;

export function tileLook(id: number): TileLook {
	const n = Math.abs(Math.trunc(id)) || 0;
	const hue = Math.round((n * GOLDEN + 18) % 360);
	// Step 3 is coprime with the pattern count, so ten ids in a row get ten patterns.
	const pattern = PATTERNS[(n * 3) % PATTERNS.length];
	return { hue, pattern };
}

/** The initials of a File title for the tab of the tile: "North End" gives "NE", "boise" gives "BO". */
export function tileInitials(title: string): string {
	const words = title.trim().split(/\s+/).filter((w) => /[\p{L}\p{N}]/u.test(w));
	if (!words.length) return '?';
	if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
	return (words[0][0] + words[1][0]).toUpperCase();
}

/**
 * The vertical step between tiles in the stack. The tiles overlap more when there are more of them, so that
 * all of them fit the height. The step is at most max and at least min.
 */
export function stackStep(count: number, height: number, tileH: number, min = 6, max = 0.62 * tileH): number {
	if (count <= 1) return max;
	const fit = (height - tileH) / (count - 1);
	return Math.max(min, Math.min(max, fit));
}
