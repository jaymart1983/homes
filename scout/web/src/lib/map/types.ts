import type { PinProps } from '../plan/types';

export type Selection =
	| { kind: 'listing'; id: number }
	| { kind: 'campground'; properties: Record<string, unknown> }
	| { kind: 'plan_notes'; notes: PinProps[] };

export interface CameraRequest {
	center: [number, number];
	zoom: number;
	nonce: number;
}
