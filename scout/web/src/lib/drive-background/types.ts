// Types of the background drive mode (OPT-DRIVE, PLAN.md section 13.9).
// The background drive mode is optional. Three switches keep it off by default (see switch.ts).

/** One position from the native location session or from watchPosition. */
export interface DrivePosition {
	lat: number;
	lon: number;
	/** Horizontal accuracy in meters. Null when the source does not give it. */
	accuracy?: number | null;
	/** Time of the position in milliseconds since 1970-01-01 UTC. */
	timestamp: number;
}

/** One listing feature of the loaded listing GeoJSON (GET /api/listings.geojson). */
export interface ListingFeature {
	type: 'Feature';
	id?: number | string;
	geometry: { type: string; coordinates: unknown } | null;
	properties: Record<string, unknown> | null;
}

/** A "new" or "price change" mark. The marks come from core.listing_event. */
export type DriveMark = 'new' | 'price_change' | null;

/** One listing near the position, with the values that a card, an alert and a Live Activity need. */
export interface NearbyListing {
	id: number;
	lat: number;
	lon: number;
	distanceM: number;
	price: number | null;
	beds: number | null;
	baths: number | null;
	sqft: number | null;
	address: string | null;
	city: string | null;
	mark: DriveMark;
}

/** Content of the Live Activity. ScoutDriveAttributes.ContentState in Swift has the same keys. */
export interface DriveActivityState {
	/** Time of the update in seconds since 1970-01-01 UTC. */
	updatedAt: number;
	/** Number of eligible listings inside the alert radius. */
	nearbyCount: number;
	/** The nearest listings, nearest first. Three items or fewer. */
	items: DriveActivityItem[];
}

export interface DriveActivityItem {
	id: number;
	/** Short price text, for example "$625k". */
	price: string;
	/** Short facts text, for example "3 bd 2 ba". */
	facts: string;
	/** Distance text, for example "0.4 mi". */
	distance: string;
	/** "new", "price" or an empty text. */
	mark: string;
}

/** A local notification for one new nearby listing. */
export interface DriveNotice {
	listingId: number;
	title: string;
	body: string;
	/** App path of the listing (PLAN.md section 7.5), for example "/l/123". */
	path: string;
}
