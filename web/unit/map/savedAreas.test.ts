// Unit tests of the Saved Areas helpers, the draw helpers and the camera of this tab (stream S5).
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { parseFocus, readSessionCamera, writeSessionCamera } from '../../src/lib/map/camera.ts';
import { dedupe, draftFeatures, polygonOf } from '../../src/lib/map/draw.ts';
import { cameraFor, cleanBounds, cleanName, nameTaken, outline, readSelected, SELECTED_KEY, writeSelected, type SavedArea } from '../../src/lib/map/savedAreas.ts';

function memory() {
	const data = new Map<string, string>();
	return {
		data,
		getItem: (k: string) => data.get(k) ?? null,
		setItem: (k: string, v: string) => void data.set(k, v),
		removeItem: (k: string) => void data.delete(k)
	};
}

const AREA: SavedArea = {
	id: 7,
	name: 'Lehi',
	bounds: [-111.95, 40.35, -111.8, 40.45],
	geometry: {
		type: 'Polygon',
		coordinates: [
			[
				[-111.95, 40.35],
				[-111.8, 40.35],
				[-111.8, 40.45],
				[-111.95, 40.45],
				[-111.95, 40.35]
			]
		]
	},
	source: 'bounds',
	listing_count: 12,
	created_by: 1
};

describe('saved areas', () => {
	it('fit the map to the bounds of the area', () => {
		const c = cameraFor(AREA, 5);
		assert.deepEqual(c, {
			bounds: [
				[-111.95, 40.35],
				[-111.8, 40.45]
			],
			nonce: 5
		});
	});

	it('draw the outline of the selected area only', () => {
		assert.equal(outline(null).features.length, 0);
		const fc = outline(AREA);
		assert.equal(fc.features.length, 1);
		assert.deepEqual(fc.features[0].geometry, AREA.geometry);
	});

	it('check the name', () => {
		assert.equal(cleanName('  Lehi   north '), 'Lehi north');
		assert.equal(cleanName('   '), null);
		assert.equal(cleanName('x'.repeat(61)), null);
		assert.equal(nameTaken([AREA], 'lehi'), true);
		assert.equal(nameTaken([AREA], 'lehi', 7), false, 'A rename to the same name is not a duplicate.');
		assert.equal(nameTaken([AREA], 'Boise'), false);
	});

	it('keep the selection in localStorage', () => {
		const store = memory();
		assert.equal(readSelected(store), null);
		writeSelected(7, store);
		assert.equal(store.data.get(SELECTED_KEY), '7');
		assert.equal(readSelected(store), 7);
		writeSelected(null, store);
		assert.equal(readSelected(store), null);
		store.setItem(SELECTED_KEY, 'abc');
		assert.equal(readSelected(store), null);
		assert.equal(readSelected(null), null);
	});

	it('round the view bounds and keep them in the world', () => {
		assert.deepEqual(cleanBounds([-181.1234567, 40.1234567, -111.0000001, 95]), [-180, 40.123457, -111, 90]);
	});
});

describe('draw', () => {
	const same = (a: [number, number], b: [number, number]) => a[0] === b[0] && a[1] === b[1];

	it('removes a repeated point (the double-click)', () => {
		assert.deepEqual(
			dedupe(
				[
					[0, 0],
					[1, 0],
					[1, 0],
					[1, 1]
				],
				same
			),
			[
				[0, 0],
				[1, 0],
				[1, 1]
			]
		);
	});

	it('closes the polygon from three points', () => {
		assert.equal(
			polygonOf([
				[0, 0],
				[1, 0]
			]),
			null
		);
		const p = polygonOf([
			[0, 0],
			[1, 0],
			[1, 1]
		])!;
		const ring = p.coordinates[0];
		assert.equal(ring.length, 4);
		assert.deepEqual(ring[0], ring[3]);
	});

	it('shows the draft points, line and fill', () => {
		const kinds = (n: number) =>
			draftFeatures(
				[
					[0, 0],
					[1, 0],
					[1, 1]
				].slice(0, n) as [number, number][]
			).features.map((f) => f.properties?.kind);
		assert.deepEqual(kinds(1), ['point']);
		assert.deepEqual(kinds(2), ['point', 'point', 'line']);
		assert.deepEqual(kinds(3), ['point', 'point', 'point', 'line', 'line', 'line', 'fill']);
	});
});

describe('camera', () => {
	it('keeps the camera of this tab', () => {
		const store = memory();
		assert.equal(readSessionCamera(store), null);
		writeSessionCamera({ center: [-111.1234567, 40.7654321], zoom: 12.3456 }, store);
		assert.deepEqual(readSessionCamera(store), { center: [-111.123457, 40.765432], zoom: 12.35 });
		store.setItem('scout.camera', '{"center":[500,1],"zoom":3}');
		assert.equal(readSessionCamera(store), null);
		store.setItem('scout.camera', 'not json');
		assert.equal(readSessionCamera(store), null);
	});

	it('parses the ?c= link focus', () => {
		const url = (q: string) => ({ searchParams: new URLSearchParams(q) });
		assert.deepEqual(parseFocus(url('c=40.7,-111.9,13')), { center: [-111.9, 40.7], zoom: 13 });
		assert.equal(parseFocus(url('c=91,0,3')), null);
		assert.equal(parseFocus(url('c=1,2')), null);
		assert.equal(parseFocus(url('')), null);
	});
});
