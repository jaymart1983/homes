export type Selection =
	| { kind: 'listing'; id: number }
	| { kind: 'campground'; properties: Record<string, unknown> };

export interface CameraRequest {
	center: [number, number];
	zoom: number;
	nonce: number;
}
