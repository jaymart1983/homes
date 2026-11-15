import type { PinProps } from '../plan/types';

export type Selection =
	| { kind: 'listing'; id: number }
	| { kind: 'stack'; key: string; ids: number[] }
	| { kind: 'campground'; properties: Record<string, unknown> }
	| { kind: 'plan_notes'; notes: PinProps[] };

export interface CameraRequest {
	center?: [number, number];
	zoom?: number;
	/** Fit the map to these bounds (west-south, east-north). */
	bounds?: [[number, number], [number, number]];
	nonce: number;
}
