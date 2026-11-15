import type { PinProps } from '../plan/types';

export type Selection =
	| { kind: 'listing'; id: number }
	| { kind: 'stack'; key: string; ids: number[] }
	| { kind: 'campground'; properties: Record<string, unknown> }
	| { kind: 'plan_notes'; notes: PinProps[] }
	// UI-02: a place (also a campground) and the event pins under one tap.
	| { kind: 'place'; id: number; properties: Record<string, unknown>; point: [number, number] | null }
	| { kind: 'events'; pins: Record<string, unknown>[] };

export interface CameraRequest {
	center?: [number, number];
	zoom?: number;
	/** Fit the map to these bounds (west-south, east-north). */
	bounds?: [[number, number], [number, number]];
	nonce: number;
}
