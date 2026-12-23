// The record reference of a rich text chip. A copy of the Ref type of lib/chat/types.ts (AIR-PLAN 3.2).

export type EntityType = 'area' | 'listing' | 'place' | 'event';

export interface Ref {
	entity_type: EntityType;
	entity_id: number;
	name: string | null;
}
