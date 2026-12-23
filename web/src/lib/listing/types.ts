// Types of the listing API answers (scout/scout/api/listings.py and photos.py).
import type { PortalLink } from './links';

export interface PhotoSummary {
	count: number;
	passes_filter: boolean;
	reason: string | null;
	message: string | null;
	proxy_ready: boolean;
	cover: { seq: number; medium: string; large: string | null } | null;
}

export interface ListingEvent {
	at: string;
	kind: string;
	price: number | null;
	status: string | null;
	source: string;
}

export interface ListingDetailText {
	description: string | null;
	parcel_apn: string | null;
	stories: number | null;
	year_renovated: number | null;
	insurance_estimate: number | null;
	property_tax_rate: number | null;
	mls_source_name: string | null;
	mls_disclaimer: string | null;
	fetched_at: string | null;
}

export type Listing = Record<string, unknown> & {
	id: number;
	lat: number;
	lon: number;
	events: ListingEvent[];
	portal_links?: PortalLink[];
	/** Z-02: the Zillow subtype of the listing, or null when no Zillow row has this listing. */
	zillow_subtype?: string | null;
	photos?: PhotoSummary;
	detail?: ListingDetailText | null;
};
