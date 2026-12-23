// Unit tests of the Saved Area helpers for areas of AiR and AiF (round 4). The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { areaTitle, sameAreas, type SavedArea } from '../../src/lib/map/savedAreas.ts';

function area(over: Partial<SavedArea> = {}): SavedArea {
	return {
		id: 1,
		name: 'Daybreak',
		bounds: [-112, 40.5, -111.9, 40.6],
		geometry: { type: 'Polygon', coordinates: [] },
		source: 'drawn',
		listing_count: 4,
		created_by: 1,
		...over
	};
}

describe('Saved Areas of AiR and AiF', () => {
	it('the tooltip names the AI author and the boundary note', () => {
		assert.equal(areaTitle(area(), '4'), '4 listings');
		assert.equal(areaTitle(area({ source: 'aif', note: 'County GIS polygon' }), '4'), '4 listings · Saved by AiF · County GIS polygon');
		assert.equal(areaTitle(area({ source: 'air', note: null }), '4'), '4 listings · Saved by AiR');
	});

	it('the poll keeps the list when nothing changed', () => {
		assert.equal(sameAreas([area()], [area()]), true);
		assert.equal(sameAreas([area()], [area(), area({ id: 2 })]), false);
		assert.equal(sameAreas([area()], [area({ bounds: [-112, 40.5, -111.8, 40.6] })]), false);
		assert.equal(sameAreas([area()], [area({ listing_count: 5 })]), false);
	});
});
