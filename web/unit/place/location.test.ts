// Unit tests of the location check on the place card and the map: the "Location unverified" note,
// its "Hide" button, the "Wrong location" action, "Undo", and the default map filter. No request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { isUnverified, locationView, readLocation, UNVERIFIED_NOTE } from '../../src/lib/place/location.ts';
import { mergePlaces, withHidden } from '../../src/lib/map/layers/places.ts';

describe('readLocation', () => {
	it('reads the payload of the status API', () => {
		assert.deepEqual(readLocation({ class: 'suspect', reason: 'google-name-far', hidden: false, report_change_set_id: null }), {
			class: 'suspect',
			reason: 'google-name-far',
			hidden: false,
			report_change_set_id: null
		});
	});

	it('gives no class for a bad answer', () => {
		for (const raw of [null, undefined, 3, 'x', { class: 'odd', report_change_set_id: -2 }]) {
			const loc = readLocation(raw);
			assert.equal(loc.class, null);
			assert.equal(loc.report_change_set_id, null);
			assert.equal(loc.hidden, false);
		}
	});
});

describe('locationView (card note and buttons)', () => {
	it('shows the unverified note with Hide for a suspect place', () => {
		const v = locationView(readLocation({ class: 'suspect', reason: 'google-name-far' }));
		assert.equal(v.note, UNVERIFIED_NOTE);
		assert.equal(v.note, 'Location unverified');
		assert.equal(v.hide, true);
		assert.equal(v.report, false);
		assert.equal(v.undo, false);
		assert.match(v.title, /200 m/);
	});

	it('shows only the small Wrong location action for other classes', () => {
		for (const cls of ['verified', 'moved', 'unknown', null]) {
			const v = locationView(readLocation({ class: cls }));
			assert.equal(v.note, null);
			assert.equal(v.hide, false);
			assert.equal(v.report, true);
			assert.equal(v.undo, false);
		}
	});

	it('shows Undo after a report', () => {
		const v = locationView(readLocation({ class: 'reported', reason: 'person', hidden: true, report_change_set_id: 41 }));
		assert.equal(v.note, 'Hidden: wrong location');
		assert.equal(v.undo, true);
		assert.equal(v.report, false);
		assert.equal(v.hide, false);
	});

	it('shows no Undo when the report has no change set', () => {
		assert.equal(locationView(readLocation({ class: 'reported', hidden: true })).undo, false);
	});

	it('shows nothing while the status loads', () => {
		assert.deepEqual(locationView(null), { note: null, title: '', hide: false, report: false, undo: false });
	});
});

describe('map filter', () => {
	const fc = {
		type: 'FeatureCollection' as const,
		features: [
			{ type: 'Feature' as const, id: 1, geometry: { type: 'Point' as const, coordinates: [0, 0] }, properties: { category: 'coffee', status: 'open', location_class: 'verified' } },
			{ type: 'Feature' as const, id: 2, geometry: { type: 'Point' as const, coordinates: [0, 0] }, properties: { category: 'coffee', status: 'open', location_class: 'suspect' } },
			{ type: 'Feature' as const, id: 3, geometry: { type: 'Point' as const, coordinates: [0, 0] }, properties: { category: 'coffee', status: 'unknown', location_class: null } }
		]
	};
	const ids = (x: { features: { id?: unknown }[] }) => x.features.map((f) => f.id);

	it('hides a suspect place by default', () => {
		assert.equal(isUnverified(fc.features[1].properties), true);
		assert.deepEqual(ids(mergePlaces({ coffee: fc } as never, ['coffee'], false)), [1, 3]);
	});

	it('follows the server flag "unverified" (setting places.show_unverified false)', () => {
		const flagged = {
			type: 'FeatureCollection' as const,
			features: fc.features.map((f) => ({ ...f, properties: { ...f.properties, unverified: f.id !== 1 } }))
		};
		assert.deepEqual(ids(mergePlaces({ coffee: flagged } as never, ['coffee'], false)), [1]);
		assert.deepEqual(ids(mergePlaces({ coffee: flagged } as never, ['coffee'], false, true)), [1, 2, 3]);
		assert.equal(isUnverified({ location_class: 'suspect', unverified: false }), false);
	});

	it('shows it with Show unverified places', () => {
		assert.deepEqual(ids(mergePlaces({ coffee: fc } as never, ['coffee'], false, true)), [1, 2, 3]);
	});

	it('hides a reported place on this page and shows it again after Undo', () => {
		const hidden = withHidden(fc as never, 3, true);
		assert.deepEqual(ids(mergePlaces({ coffee: hidden }, ['coffee'], false, true)), [1, 2]);
		const back = withHidden(hidden, 3, false);
		assert.deepEqual(ids(mergePlaces({ coffee: back }, ['coffee'], false, true)), [1, 2, 3]);
	});
});
