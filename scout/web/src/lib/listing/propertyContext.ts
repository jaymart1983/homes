// Property context of the listing panel (work package PC-9, subsystem-property-context.md 6.6).
//
// - The app calculates each text and each value (scout/scout/records/property_context.py).
//   The MCP tool get_property_context returns the same values.
// - The request reads stored rows only. The app sends no outside request for it.
// - Each value is plain text or a number. No value reaches the page as HTML.

import { api } from '../api';

export interface ModelRange {
	shown: boolean;
	role: 'primary' | 'second';
	low: number;
	mid: number;
	high: number;
	range_short: string;
	range_note: string;
	range_text: string;
	mid_text: string;
}

export interface Flood {
	text: string;
	value_text: string | null;
	note: string | null;
	required: boolean;
	required_text: string | null;
	low: number | null;
	mid: number | null;
	high: number | null;
	source: 'floodinfo' | 'openfema' | null;
	zone: string | null;
	zone_group: string | null;
	flood_factor: number | null;
}

export interface Quote {
	id: number;
	line: 'ho3' | 'flood' | 'earthquake';
	carrier: string | null;
	quoted_on: string | null;
	dwelling_limit: number | null;
	deductible: number | null;
	liability_limit: number | null;
	premium: number | null;
}

export interface Factor {
	key: string;
	label: string;
	value: number | null;
	applies_to: 'all' | 'high';
}

export interface InsuranceDetail {
	sources: { key: string; name: string; url: string | null }[];
	reference_scenario: string;
	assumptions: string[];
	factors: Factor[];
	inputs: Record<string, unknown>;
	notes: string[];
}

export interface Insurance {
	title: string;
	state: 'ok' | 'not_calculated' | 'no_house' | 'no_coverage_input';
	primary: 'model' | 'redfin' | 'quotes' | null;
	label: string | null;
	headline: string;
	model: ModelRange | null;
	status: string;
	calibrated: boolean;
	k_area: number | null;
	redfin: { amount: number | null; text: string; role: 'primary' | 'second' };
	flood: Flood;
	earthquake: { text: string };
	quotes: Quote[];
	detail: InsuranceDetail;
	method_version: string | null;
	computed_at: string | null;
}

export interface NewOwnerTax {
	status: string;
	text: string;
	amount_usd: number | null;
	formula: string | null;
	message: string | null;
	notes: string[] | null;
	rate_year: number | null;
}

export interface Tax {
	current_owner: { text: string; year: number | null; amount: number | null };
	new_owner: NewOwnerTax;
	treasurer: { name: string; url: string } | null;
}

export interface Hazards {
	flood_zone: string | null;
	flood_zone_subtype: string | null;
	flood_sfha: boolean | null;
	flood_factor: number | null;
	wildfire_boundary: boolean | null;
	liquefaction_class: string | null;
	fault_rupture_zone: boolean | null;
	fault_distance_m: number | null;
	nri_wildfire_rating: string | null;
	nri_risk_rating: string | null;
	computed_at: string | null;
}

export interface PermitLink {
	area_name: string;
	kind: 'permit_portal' | 'permit_report';
	url: string;
	search_url: string | null;
	software: string | null;
	verified: boolean;
	public_search: string | null;
}

export interface PropertyContext {
	listing_id: number;
	has_detail: boolean;
	insurance: Insurance;
	tax: Tax;
	hazards: Hazards | null;
	transit: { trax_station_m: number | null; frontrunner_station_m: number | null } | null;
	parcel: { apn: string | null; match: string | null; market_value: number | null; tax_year: number | null };
	permit_links: PermitLink[];
}

export function loadPropertyContext(listingId: number, signal?: AbortSignal): Promise<PropertyContext> {
	return api<PropertyContext>(`/api/listings/${listingId}/property-context`, { signal });
}

const LIQUEFACTION: Record<string, string> = { VL: 'Very low', L: 'Low', M: 'Moderate', H: 'High' };
const LINE: Record<string, string> = { ho3: 'Home', flood: 'Flood', earthquake: 'Earthquake' };
const INPUT_LABELS: [string, string][] = [
	['C', 'Dwelling coverage (C)'],
	['C_basis', 'Coverage from'],
	['N', 'NAIC curve value (N)'],
	['S', 'Shape factor (S)'],
	['T_ID', 'Idaho trend (T)'],
	['column', 'Construction column'],
	['construction_basis', 'Construction from'],
	['year_built', 'Year built'],
	['roof_age', 'Roof age']
];

function yesNo(v: boolean | null): string | null {
	return v === null ? null : v ? 'Yes' : 'No';
}

/** Distance text: meters below 1,000 m, else kilometers with one decimal. */
export function distance(m: number | null): string | null {
	if (m === null || !Number.isFinite(m)) return null;
	return m < 1000 ? `${Math.round(m)} m` : `${(m / 1000).toFixed(1)} km`;
}

export function lineText(line: string): string {
	return LINE[line] ?? line;
}

/** Hazard and transit rows with a stored value. A row with no value is not in the list. */
export function hazardRows(c: PropertyContext): { label: string; value: string; tip?: string }[] {
	const h = c.hazards;
	const t = c.transit;
	const rows: { label: string; value: string | null; tip?: string }[] = [];
	if (h) {
		rows.push(
			{ label: 'Flood zone', value: h.flood_zone, tip: h.flood_zone_subtype ?? undefined },
			{ label: 'Flood factor', value: h.flood_factor === null ? null : `${h.flood_factor} of 10`, tip: 'First Street flood factor, 1 to 10.' },
			{ label: 'Wildfire boundary', value: yesNo(h.wildfire_boundary) },
			{ label: 'Wildfire rating', value: h.nri_wildfire_rating, tip: 'FEMA National Risk Index rating of the census tract.' },
			{ label: 'Liquefaction', value: h.liquefaction_class ? (LIQUEFACTION[h.liquefaction_class] ?? h.liquefaction_class) : null },
			{ label: 'Fault rupture zone', value: yesNo(h.fault_rupture_zone) },
			{ label: 'Nearest fault', value: distance(h.fault_distance_m), tip: 'Straight-line distance to the nearest mapped fault.' }
		);
	}
	if (t) {
		rows.push({ label: 'TRAX station', value: distance(t.trax_station_m) }, { label: 'FrontRunner station', value: distance(t.frontrunner_station_m) });
	}
	return rows.filter((r): r is { label: string; value: string; tip?: string } => !!r.value);
}

/** The model inputs of the detail drawer as label and value rows. */
export function inputRows(d: InsuranceDetail): { label: string; value: string }[] {
	const out: { label: string; value: string }[] = [];
	for (const [key, label] of INPUT_LABELS) {
		const v = d.inputs[key];
		if (v === null || v === undefined || v === '') continue;
		out.push({ label, value: typeof v === 'number' && key !== 'year_built' ? v.toLocaleString('en-US', { maximumFractionDigits: 4 }) : String(v) });
	}
	return out;
}

export function factorText(f: Factor): string {
	const value = f.value === null ? '' : ` × ${f.value}`;
	return `${f.label}${value}${f.applies_to === 'high' ? ' (high value only)' : ''}`;
}

/** Tooltip of the new-owner tax line: the formula and each note. */
export function taxTip(t: NewOwnerTax): string {
	return [t.formula, ...(t.notes ?? [])].filter(Boolean).join(' ');
}

export function permitLabel(l: PermitLink): string {
	return l.kind === 'permit_portal' ? `Search permits at ${l.area_name} portal` : `${l.area_name} permit reports`;
}
