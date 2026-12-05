// Unit tests of the segment snap (lib/map/snap.ts), the draw helpers and the area filter (owner, 2026-11-18).
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { filterToArea, inRing, pointTest } from '../../src/lib/map/areaFilter.ts';
import { crossingSegments, draftFeatures, featureLines, lineOf, polygonOf, ringOf, type Segment } from '../../src/lib/map/draw.ts';
import type { FeatureCollection } from '../../src/lib/map/layers/listings.ts';
import { buildGraph, capRing, cleanRing, firstCrossing, nearestEdge, piecesCross, shortestPath, simplify, snapSegment, SNAP_DEFAULTS, type Pt, type SnapOptions } from '../../src/lib/map/snap.ts';

function opts(over: Partial<SnapOptions> = {}): SnapOptions {
	return { ...SNAP_DEFAULTS, deadline: Number.POSITIVE_INFINITY, now: () => 0, ...over };
}

/** A road with a bend: (0,0) to (100,0) to (100,100). */
const BEND: Pt[] = [
	[0, 0],
	[100, 0],
	[100, 100]
];

describe('snap graph', () => {
	it('joins points that round to one half pixel into one node', () => {
		const g = buildGraph(
			[
				[
					[0, 0],
					[10, 0]
				],
				[
					[10.1, 0.1],
					[10, 10]
				]
			],
			opts()
		);
		assert.equal(g.xs.length, 3);
		assert.equal(g.adj[1].length, 2);
	});

	it('joins a line cut at a tile edge to the line of the next tile', () => {
		// Tile A ends at x = 50 a little under the line of tile B, which starts at x = 48 (the tile buffer).
		const g = buildGraph(
			[
				[
					[0, 0],
					[50, 0.4]
				],
				[
					[48, 0],
					[120, 0]
				]
			],
			opts()
		);
		const s = 0;
		const t = g.xs.findIndex((x, i) => x === 120 && g.ys[i] === 0);
		assert.ok(shortestPath(g, s, t, opts()));
	});

	it('finds the nearest line piece and the projected point', () => {
		const g = buildGraph([BEND], opts());
		const hit = nearestEdge(g, [50, 8], 14)!;
		assert.deepEqual(hit.point, [50, 0]);
		assert.equal(hit.dist, 8);
		assert.equal(nearestEdge(g, [50, 30], 14), null);
	});

	it('takes the shortest route of a small network', () => {
		// Two routes from A to B: a short one through C and a long one through D.
		const g = buildGraph(
			[
				[
					[0, 0],
					[50, 10],
					[100, 0]
				],
				[
					[0, 0],
					[50, 80],
					[100, 0]
				]
			],
			opts()
		);
		const path = shortestPath(g, 0, 2, opts())!;
		assert.deepEqual(
			path.map((i) => [g.xs[i], g.ys[i]]),
			[
				[0, 0],
				[50, 10],
				[100, 0]
			]
		);
	});
});

describe('snap segment', () => {
	it('follows the road between two clicks near it', () => {
		const r = snapSegment([10, 5], [95, 90], [BEND], opts());
		assert.equal(r.snapped, true);
		assert.deepEqual(r.path[0], [10, 0]);
		assert.deepEqual(r.start, [10, 0]);
		// The route starts and ends on the road next to the clicks. The points move there, so no jog is left.
		assert.deepEqual(r.path[r.path.length - 1], [100, 90]);
		assert.deepEqual(r.end, [100, 90]);
		// The route goes through the bend of the road.
		assert.ok(r.path.some(([x, y]) => x === 100 && y === 0));
	});

	it('is straight with no line near a click', () => {
		const r = snapSegment([10, 5], [60, 60], [BEND], opts());
		assert.deepEqual(r, { path: [[10, 5], [60, 60]], snapped: false });
	});

	it('is straight with no lines, a short segment or two unconnected lines', () => {
		assert.equal(snapSegment([0, 0], [100, 100], [], opts()).snapped, false);
		assert.equal(snapSegment([0, 0], [5, 0], [BEND], opts()).snapped, false);
		const apart: Pt[][] = [
			[
				[0, 0],
				[40, 0]
			],
			[
				[100, 60],
				[100, 100]
			]
		];
		assert.equal(snapSegment([10, 2], [98, 90], apart, opts()).snapped, false);
	});

	it('is straight when the route is a long detour', () => {
		// A loop road: the clicks are 20 px apart, the road between them is about 400 px long.
		const loop: Pt[] = [
			[0, 0],
			[0, 200],
			[20, 200],
			[20, 0]
		];
		assert.equal(snapSegment([2, 0], [18, 0], [loop], opts()).snapped, false);
	});

	it('is straight along a straight road (no benefit)', () => {
		const road: Pt[] = [
			[0, 0],
			[200, 0]
		];
		assert.equal(snapSegment([10, 3], [190, 3], [road], opts()).snapped, false);
	});

	it('is straight when a cap is hit', () => {
		assert.equal(snapSegment([10, 5], [95, 90], [BEND], opts({ maxNodes: 2 })).snapped, false);
		let t = 0;
		const late = opts({ deadline: 5, now: () => (t += 10) });
		assert.equal(snapSegment([10, 5], [95, 90], [BEND], late).snapped, false);
	});

	it('stays fast on a dense grid of roads', () => {
		const lines: Pt[][] = [];
		for (let i = 0; i <= 60; i++) {
			lines.push(Array.from({ length: 61 }, (_, j): Pt => [i * 10, j * 10]));
			lines.push(Array.from({ length: 61 }, (_, j): Pt => [j * 10, i * 10]));
		}
		const start = performance.now();
		const r = snapSegment([1, 3], [597, 598], lines, { ...opts(), now: () => performance.now(), deadline: start + 1000 });
		assert.ok(performance.now() - start < 1000);
		assert.equal(r.snapped, true);
	});
});

describe('simplify', () => {
	it('drops the points on a straight line and keeps the corners', () => {
		const out = simplify(
			[
				[0, 0],
				[5, 0.1],
				[10, 0],
				[10, 10]
			],
			0.75
		);
		assert.deepEqual(out, [
			[0, 0],
			[10, 0],
			[10, 10]
		]);
	});

	it('caps a ring at a point count and keeps it closed', () => {
		const ring: Pt[] = Array.from({ length: 3000 }, (_, i) => {
			const a = (2 * Math.PI * i) / 3000;
			return [-111.9 + 0.05 * Math.cos(a), 40.6 + 0.05 * Math.sin(a)];
		});
		ring.push(ring[0]);
		const out = capRing(ring, 2000);
		assert.ok(out.length <= 2000 && out.length >= 4);
		assert.deepEqual(out[0], out[out.length - 1]);
		assert.equal(capRing(ring.slice(0, 10), 2000).length, 10);
	});
});

describe('draw with segments', () => {
	const pts: [number, number][] = [
		[0, 0],
		[1, 0],
		[1, 1]
	];
	const segs: Segment[] = [
		{ path: [[0.5, -0.1]], snapped: true },
		{ path: [], snapped: false }
	];

	it('puts the segment points between the clicked points', () => {
		assert.deepEqual(lineOf(pts, segs), [[0, 0], [0.5, -0.1], [1, 0], [1, 1]]);
		const poly = polygonOf(pts, segs, [[0.5, 0.6]])!;
		assert.deepEqual(poly.coordinates[0], [[0, 0], [0.5, -0.1], [1, 0], [1, 1], [0.5, 0.6], [0, 0]]);
	});

	it('marks the first point from three points', () => {
		const fc = draftFeatures(pts, segs);
		const first = fc.features.find((f) => f.id === 0)!;
		assert.equal(first.properties?.first, true);
		assert.equal(draftFeatures(pts.slice(0, 2)).features[0].properties?.first, false);
	});

	it('takes line features and water edges, once each', () => {
		const road = { type: 'LineString', coordinates: [[0, 0], [1, 1]] };
		const lake = { type: 'Polygon', coordinates: [[[0, 0], [1, 0], [1, 1], [0, 0]]] };
		const feats = [
			{ geometry: road, layer: { type: 'line' }, sourceLayer: 'transportation' },
			{ geometry: road, layer: { type: 'line' }, sourceLayer: 'transportation' },
			{ geometry: lake, layer: { type: 'fill' }, sourceLayer: 'water' },
			{ geometry: lake, layer: { type: 'fill' }, sourceLayer: 'landuse' },
			{ geometry: { type: 'Point', coordinates: [0, 0] }, layer: { type: 'symbol' }, sourceLayer: 'place' }
		] as unknown as Parameters<typeof featureLines>[0];
		const lines = featureLines(feats, (p) => [p[0] * 10, p[1] * 10]);
		assert.equal(lines.length, 2);
		assert.deepEqual(lines[0], [[0, 0], [10, 10]]);
	});
});

describe('area filter', () => {
	const square = [
		[0, 0],
		[10, 0],
		[10, 10],
		[0, 10],
		[0, 0]
	];
	const hole = [
		[4, 4],
		[6, 4],
		[6, 6],
		[4, 6],
		[4, 4]
	];

	it('tests a point against a ring', () => {
		assert.equal(inRing(5, 5, square), true);
		assert.equal(inRing(15, 5, square), false);
	});

	it('handles holes and several parts', () => {
		const t = pointTest({
			type: 'MultiPolygon',
			coordinates: [[square, hole], [square.map(([x, y]) => [x + 20, y])]]
		});
		assert.equal(t(2, 2), true);
		assert.equal(t(5, 5), false);
		assert.equal(t(25, 5), true);
		assert.equal(t(15, 5), false);
	});

	it('keeps only the listings inside the area, and all with no area', () => {
		const fc: FeatureCollection = {
			type: 'FeatureCollection',
			features: [
				{ type: 'Feature', id: 1, geometry: { type: 'Point', coordinates: [2, 2] }, properties: {} },
				{ type: 'Feature', id: 2, geometry: { type: 'Point', coordinates: [12, 2] }, properties: {} },
				{ type: 'Feature', id: 3, geometry: null, properties: {} }
			]
		};
		assert.deepEqual(
			filterToArea(fc, { type: 'Polygon', coordinates: [square] }).features.map((f) => f.id),
			[1]
		);
		assert.equal(filterToArea(fc, null), fc);
	});
});

describe('ring checks (owner, 2026-11-18: "edges must not cross")', () => {
	it('tells crossing, touching and overlapping pieces from free ones', () => {
		assert.equal(piecesCross([0, 0], [10, 10], [0, 10], [10, 0]), true);
		assert.equal(piecesCross([0, 0], [10, 0], [0, 5], [10, 5]), false);
		// Shared ends do not count.
		assert.equal(piecesCross([0, 0], [10, 0], [10, 0], [10, 10]), false);
		// A point on the other piece is a touch.
		assert.equal(piecesCross([0, 0], [10, 0], [5, 0], [5, 5]), true);
		// Pieces on one line that overlap.
		assert.equal(piecesCross([0, 0], [10, 0], [5, 0], [15, 0]), true);
		assert.equal(piecesCross([0, 0], [10, 0], [11, 0], [15, 0]), false);
	});

	it('removes the spike of a route that goes out to the click and back', () => {
		// A square with a spike at the top edge: (5,10) -> (5,13) -> (5,10).
		const ring: Pt[] = [
			[0, 0],
			[10, 0],
			[10, 10],
			[5, 10],
			[5, 13],
			[5, 10],
			[0, 10],
			[0, 0]
		];
		assert.ok(firstCrossing(ring));
		const out = cleanRing(ring, [0, 0, 1, 1, 1, 2, 3]);
		assert.deepEqual(out.ring, [
			[0, 0],
			[10, 0],
			[10, 10],
			[5, 10],
			[0, 10],
			[0, 0]
		]);
		assert.deepEqual(out.tags, [0, 0, 1, 2, 3]);
		assert.equal(firstCrossing(out.ring), null);
	});

	it('finds a bow tie and a fold back on one line', () => {
		const tie: Pt[] = [
			[0, 0],
			[10, 10],
			[10, 0],
			[0, 10],
			[0, 0]
		];
		assert.deepEqual(firstCrossing(tie), [0, 2]);
		const square: Pt[] = [
			[0, 0],
			[10, 0],
			[10, 10],
			[0, 10],
			[0, 0]
		];
		assert.equal(firstCrossing(square), null);
	});

	it('names the drawn segments that cross, and none for a clean shape', () => {
		const pts: [number, number][] = [
			[0, 0],
			[0.01, 0],
			[0.01, 0.01],
			[0, 0.01]
		];
		assert.equal(crossingSegments(pts, []), null);
		// Segment 1 is a snapped road that swings out past the closing edge (segment 3).
		const segs: Segment[] = [
			{ path: [], snapped: false },
			{ path: [[-0.005, 0.005]], snapped: true },
			{ path: [], snapped: false }
		];
		assert.deepEqual(crossingSegments(pts, segs), [1, 3]);
		const f = draftFeatures(pts, segs, [1, 3]).features.filter((x) => x.properties?.kind === 'line');
		assert.deepEqual(
			f.map((x) => [x.properties?.seg, x.properties?.bad]),
			[
				[0, false],
				[1, true],
				[2, false],
				[3, true]
			]
		);
	});

	it('tags each ring piece with its drawn segment, the closing segment last', () => {
		const { ring, tags } = ringOf(
			[
				[0, 0],
				[1, 0],
				[1, 1]
			],
			[{ path: [[0.5, -0.1]], snapped: true }],
			[[0.5, 0.6]]
		);
		assert.equal(ring.length, 6);
		assert.deepEqual(tags, [0, 0, 1, 2, 2]);
	});

	it('keeps five and more points (no hidden limit)', () => {
		const pts: [number, number][] = Array.from({ length: 12 }, (_, i) => {
			const a = (2 * Math.PI * i) / 12;
			return [Math.cos(a), Math.sin(a)];
		});
		const poly = polygonOf(pts)!;
		assert.equal(poly.coordinates[0].length, 13);
		assert.equal(crossingSegments(pts), null);
	});
});
