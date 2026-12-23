export type Selection =
	| { kind: 'listing'; id: number }
	| { kind: 'stack'; key: string; ids: number[] }
	| { kind: 'campground'; properties: Record<string, unknown> }
	// UI-02: a place (also a campground) and the event pins under one tap.
	| { kind: 'place'; id: number; properties: Record<string, unknown>; point: [number, number] | null }
	| { kind: 'events'; pins: Record<string, unknown>[] }
	// AI-11b: one amenity cluster. The id is the feature id of the cluster query result.
	| { kind: 'cluster'; id: string };

export interface CameraRequest {
	center?: [number, number];
	zoom?: number;
	/** Fit the map to these bounds (west-south, east-north). */
	bounds?: [[number, number], [number, number]];
	/**
	 * Round 4: show center in the free part of the map (the map minus the panel insets of MapView).
	 * The map moves only when the point is not in view. The zoom stays.
	 */
	reveal?: boolean;
	nonce: number;
}
