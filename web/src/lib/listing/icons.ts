// Small monotone icons of the listing panel buttons. Each icon is SVG path data on a 24 x 24 grid.
// The buttons draw the paths with currentColor, so the icons follow the theme.
// Brand icons (2026-11-18): the official Zillow and Google Maps marks come from the vendored files in ./brand/
// (simple-icons 16.37.0, CC0-1.0). The page never loads an icon from a portal or another host.
// simple-icons has no Redfin mark, and no other open SVG source of the official mark exists. The Redfin button
// uses a plain "R" monogram (./brand/redfin.svg) until the owner supplies the official file.
import googleMapsSvg from './brand/googlemaps.svg?raw';
import redfinSvg from './brand/redfin.svg?raw';
import zillowSvg from './brand/zillow.svg?raw';

export interface Icon {
	/** Path data. Each path is drawn filled, or stroked when `stroke` is true. */
	paths: string[];
	stroke?: boolean;
	/** Fill with the even-odd rule (a shape with a hole). */
	evenodd?: boolean;
}

/** Read the path data of a vendored SVG file. Only the d attributes are used. No markup reaches the page. */
export function svgPaths(svg: string): string[] {
	return [...svg.matchAll(/<path[^>]*\sd="([^"]+)"/g)].map((m) => m[1]).filter((d) => /^[MmZzLlHhVvCcSsQqTtAa0-9.,\s-]+$/.test(d));
}

export const ICONS = {
	up: {
		stroke: true,
		paths: ['M7 11v9H4v-9z', 'M7 11l4-8c1.4 0 2.3 1 2 2.4L12.5 9H18a2 2 0 0 1 2 2.3l-1.2 7A2 2 0 0 1 16.8 20H7']
	},
	down: {
		stroke: true,
		paths: ['M7 13V4H4v9z', 'M7 13l4 8c1.4 0 2.3-1 2-2.4L12.5 15H18a2 2 0 0 0 2-2.3l-1.2-7A2 2 0 0 0 16.8 4H7']
	},
	report: { stroke: true, paths: ['M6 3h9l4 4v14H6z', 'M14 3v5h5', 'M9 17v-3M12 17v-6M15 17v-4'] },
	file: { stroke: true, paths: ['M6 3h8l4 4v14H6z', 'M12 10v7M8.5 13.5h7'] },
	fileOpen: { stroke: true, paths: ['M6 3h8l4 4v14H6z', 'M9 12h6M9 16h6'] },
	research: { stroke: true, paths: ['M10.5 4a6.5 6.5 0 1 1 0 13 6.5 6.5 0 0 1 0-13z', 'M15.5 15.5L20 20'] },
	photos: { stroke: true, paths: ['M3 6h18v13H3z', 'M3 16l5-5 4 4 3-3 6 6', 'M15.5 9.5h.01'] },
	redfin: { paths: svgPaths(redfinSvg), evenodd: true },
	zillow: { paths: svgPaths(zillowSvg) },
	google_maps: { paths: svgPaths(googleMapsSvg) }
} satisfies Record<string, Icon>;

export type IconName = keyof typeof ICONS;
