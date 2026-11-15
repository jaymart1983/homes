// Map search over local data only (PLAN.md section 9.4 and 12.4). No outside geocoder.
// The index holds the listing addresses of the loaded map data and the area names of /api/areas.
// A search sends no request: the index is in the browser.
import type { FeatureCollection } from '../map/layers/listings';

export interface Area {
	id: number;
	slug: string;
	name: string;
	kind: string;
	region: string;
	label_lat: number | null;
	label_lon: number | null;
	west: number | null;
	south: number | null;
	east: number | null;
	north: number | null;
}

export type SearchHit =
	| { kind: 'area'; id: number; label: string; detail: string; bounds: [[number, number], [number, number]] | null; center: [number, number] | null }
	| { kind: 'listing'; id: number; label: string; detail: string; center: [number, number] };

interface Entry {
	hit: SearchHit;
	text: string;
	words: string[];
}

export interface SearchIndex {
	entries: Entry[];
}

/** Lower case, no accents, no punctuation, single spaces. */
export function fold(s: string): string {
	return s
		.normalize('NFKD')
		.replace(/[̀-ͯ]/g, '')
		.toLowerCase()
		.replace(/[^a-z0-9]+/g, ' ')
		.trim();
}

const KIND_LABEL: Record<string, string> = {
	county: 'County',
	city: 'City',
	township: 'Township',
	district: 'Area',
	neighborhood: 'Neighborhood',
	zip: 'ZIP',
	group: 'Area group',
	region: 'Region',
	custom: 'Area'
};

function areaHit(a: Area): SearchHit {
	const ok = (v: number | null): v is number => typeof v === 'number' && Number.isFinite(v);
	const bounds = ok(a.west) && ok(a.south) && ok(a.east) && ok(a.north) ? ([[a.west, a.south], [a.east, a.north]] as [[number, number], [number, number]]) : null;
	const center = ok(a.label_lon) && ok(a.label_lat) ? ([a.label_lon, a.label_lat] as [number, number]) : null;
	const region = a.region === 'utah' ? 'Utah' : a.region === 'boise' ? 'Boise' : a.region;
	return { kind: 'area', id: a.id, label: a.name, detail: `${KIND_LABEL[a.kind] ?? 'Area'} · ${region}`, bounds, center };
}

export function buildIndex(listings: FeatureCollection, areas: Area[]): SearchIndex {
	const entries: Entry[] = [];
	for (const a of areas) {
		const text = fold(a.name);
		entries.push({ hit: areaHit(a), text, words: text.split(' ') });
	}
	for (const f of listings.features) {
		const p = f.properties ?? {};
		const c = f.geometry?.type === 'Point' ? (f.geometry.coordinates as number[]) : null;
		const street = typeof p.address_line === 'string' ? p.address_line : '';
		if (!street || !c) continue;
		const unit = typeof p.unit === 'string' && p.unit ? ` Unit ${p.unit}` : '';
		const place = [p.city, p.state, p.postal_code].filter((x) => typeof x === 'string' && x).join(', ');
		const label = street + unit;
		const text = fold(`${label} ${place}`);
		entries.push({
			hit: { kind: 'listing', id: Number(f.id ?? p.id), label, detail: place, center: [c[0], c[1]] },
			text,
			words: text.split(' ')
		});
	}
	return { entries };
}

/**
 * Return the best hits for a query. Each query word must start a word of the entry, or match a
 * house number exactly. Areas come before listings when the score is equal.
 */
export function search(index: SearchIndex, query: string, limit = 8): SearchHit[] {
	const q = fold(query);
	if (q.length < 2) return [];
	const terms = q.split(' ');
	const scored: { hit: SearchHit; score: number }[] = [];
	for (const e of index.entries) {
		let score = 0;
		let ok = true;
		for (const t of terms) {
			const i = e.words.findIndex((w) => w.startsWith(t));
			if (i < 0) {
				ok = false;
				break;
			}
			score += i === 0 ? 3 : 1;
			if (e.words[i] === t) score += 1;
		}
		if (!ok) continue;
		if (e.text.startsWith(q)) score += 5;
		if (e.hit.kind === 'area') score += 2;
		scored.push({ hit: e.hit, score });
	}
	scored.sort((a, b) => b.score - a.score || a.hit.label.localeCompare(b.hit.label));
	return scored.slice(0, limit).map((s) => s.hit);
}
