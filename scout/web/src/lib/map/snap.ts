// Snap a drawn segment to nearby line features (owner, 2026-11-18). Pure functions, no map, no DOM.
// The draw controller (draw.ts) gives the rendered line features of the segment box in screen pixels:
// roads, paths, rivers, shorelines and other lines of the basemap. This module builds a small graph of
// those lines and finds the shortest route between the two clicked points along it.
// A segment snaps only when both clicks are near a line and a route exists. Else it stays straight.
// Each step has a cap (nodes, time). A cap that is hit gives a straight segment, so the UI never freezes.

export type Pt = [number, number];

export interface SnapOptions {
	/** A click snaps to a line closer than this (pixels). */
	tolerance: number;
	/** A line end closer than this to another line joins it (pixels). Tiles cut lines at their edges. */
	join: number;
	/** The graph has at most this count of nodes. */
	maxNodes: number;
	/** The route is at most this many times the straight distance. */
	maxDetour: number;
	/** A route that stays closer than this to the straight segment gives no benefit (pixels). */
	minBend: number;
	/** Remove route points closer than this to the simplified line (pixels). */
	simplify: number;
	/** Stop at this time (ms of now()). */
	deadline: number;
	now: () => number;
}

export const SNAP_DEFAULTS: Omit<SnapOptions, 'deadline' | 'now'> = {
	tolerance: 14,
	join: 3,
	maxNodes: 6000,
	maxDetour: 3,
	minBend: 4,
	simplify: 0.75
};

export interface SnapResult {
	/** The route from a to b, both ends included. */
	path: Pt[];
	snapped: boolean;
}

/** The planar graph of the line features. */
export interface Graph {
	xs: number[];
	ys: number[];
	adj: [number, number][][];
	/** Each line piece: [u, v]. */
	edges: [number, number][];
	cell: number;
	grid: Map<string, number[]>;
}

const straight = (a: Pt, b: Pt): SnapResult => ({ path: [a, b], snapped: false });

class TooBig extends Error {}

/** Build the graph of the lines. Points that round to one half pixel are one node. Throw TooBig over maxNodes. */
export function buildGraph(lines: Pt[][], opts: Pick<SnapOptions, 'maxNodes' | 'tolerance' | 'join'>): Graph {
	const g: Graph = { xs: [], ys: [], adj: [], edges: [], cell: Math.max(16, opts.tolerance), grid: new Map() };
	const ids = new Map<string, number>();
	const node = (p: Pt): number => {
		const key = `${Math.round(p[0] * 2)},${Math.round(p[1] * 2)}`;
		let id = ids.get(key);
		if (id === undefined) {
			id = addNode(g, p);
			ids.set(key, id);
			if (g.xs.length > opts.maxNodes) throw new TooBig();
		}
		return id;
	};
	for (const line of lines) {
		let prev = -1;
		for (const p of line) {
			const id = node(p);
			if (prev >= 0 && prev !== id) addEdge(g, prev, id);
			prev = id;
		}
	}
	// A line that a tile edge cut ends near the same line of the next tile. Join each free end to the nearest
	// line piece that is not its own.
	const n = g.xs.length;
	for (let i = 0; i < n; i++) {
		if (g.adj[i].length !== 1) continue;
		const hit = nearestEdge(g, [g.xs[i], g.ys[i]], opts.join, i);
		if (hit) addEdge(g, i, attach(g, hit));
	}
	return g;
}

function addNode(g: Graph, p: Pt): number {
	g.xs.push(p[0]);
	g.ys.push(p[1]);
	g.adj.push([]);
	return g.xs.length - 1;
}

function addEdge(g: Graph, u: number, v: number): void {
	if (u === v) return;
	const w = Math.hypot(g.xs[u] - g.xs[v], g.ys[u] - g.ys[v]);
	g.adj[u].push([v, w]);
	g.adj[v].push([u, w]);
	const e = g.edges.length;
	g.edges.push([u, v]);
	const c = g.cell;
	const x0 = Math.floor(Math.min(g.xs[u], g.xs[v]) / c);
	const x1 = Math.floor(Math.max(g.xs[u], g.xs[v]) / c);
	const y0 = Math.floor(Math.min(g.ys[u], g.ys[v]) / c);
	const y1 = Math.floor(Math.max(g.ys[u], g.ys[v]) / c);
	for (let x = x0; x <= x1; x++) {
		for (let y = y0; y <= y1; y++) {
			const key = `${x},${y}`;
			const list = g.grid.get(key);
			if (list) list.push(e);
			else g.grid.set(key, [e]);
		}
	}
}

export interface EdgeHit {
	edge: number;
	point: Pt;
	dist: number;
}

/** The nearest point of a line piece within max pixels of p, or null. A piece that touches skip does not count. */
export function nearestEdge(g: Graph, p: Pt, max: number, skip = -1): EdgeHit | null {
	const c = g.cell;
	let best: EdgeHit | null = null;
	const seen = new Set<number>();
	for (let x = Math.floor((p[0] - max) / c); x <= Math.floor((p[0] + max) / c); x++) {
		for (let y = Math.floor((p[1] - max) / c); y <= Math.floor((p[1] + max) / c); y++) {
			for (const e of g.grid.get(`${x},${y}`) ?? []) {
				if (seen.has(e)) continue;
				seen.add(e);
				const [u, v] = g.edges[e];
				if (u === skip || v === skip) continue;
				const q = project(p, [g.xs[u], g.ys[u]], [g.xs[v], g.ys[v]]);
				const d = Math.hypot(q[0] - p[0], q[1] - p[1]);
				if (d <= max && (!best || d < best.dist)) best = { edge: e, point: q, dist: d };
			}
		}
	}
	return best;
}

/** The point of the piece a-b that is nearest to p. */
export function project(p: Pt, a: Pt, b: Pt): Pt {
	const dx = b[0] - a[0];
	const dy = b[1] - a[1];
	const len = dx * dx + dy * dy;
	if (len === 0) return [a[0], a[1]];
	const t = Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / len));
	return [a[0] + t * dx, a[1] + t * dy];
}

/** Split the piece at the hit point: u-v becomes u-p and p-v. Return the node p. */
function attach(g: Graph, hit: EdgeHit): number {
	const [u, v] = g.edges[hit.edge];
	if (Math.hypot(g.xs[u] - hit.point[0], g.ys[u] - hit.point[1]) < 0.01) return u;
	if (Math.hypot(g.xs[v] - hit.point[0], g.ys[v] - hit.point[1]) < 0.01) return v;
	const p = addNode(g, hit.point);
	const drop = (a: number, b: number) => {
		const i = g.adj[a].findIndex(([to]) => to === b);
		if (i >= 0) g.adj[a].splice(i, 1);
	};
	drop(u, v);
	drop(v, u);
	// The piece keeps its index and its grid cells. The cells of u-v hold u-p too.
	g.edges[hit.edge] = [u, p];
	const w = Math.hypot(g.xs[u] - g.xs[p], g.ys[u] - g.ys[p]);
	g.adj[u].push([p, w]);
	g.adj[p].push([u, w]);
	addEdge(g, p, v);
	return p;
}

/** A* search from s to t. Returns the node list, or null for no route or a hit cap. */
export function shortestPath(g: Graph, s: number, t: number, opts: Pick<SnapOptions, 'maxNodes' | 'deadline' | 'now'>): number[] | null {
	const n = g.xs.length;
	const dist = new Float64Array(n).fill(Infinity);
	const prev = new Int32Array(n).fill(-1);
	const done = new Uint8Array(n);
	const h = (i: number) => Math.hypot(g.xs[i] - g.xs[t], g.ys[i] - g.ys[t]);
	const heap = new MinHeap();
	dist[s] = 0;
	heap.push(h(s), s);
	let pops = 0;
	while (heap.size) {
		const u = heap.pop();
		if (done[u]) continue;
		done[u] = 1;
		if (u === t) break;
		if (++pops > opts.maxNodes * 2) return null;
		if ((pops & 255) === 0 && opts.now() > opts.deadline) return null;
		for (const [v, w] of g.adj[u]) {
			const d = dist[u] + w;
			if (d < dist[v]) {
				dist[v] = d;
				prev[v] = u;
				heap.push(d + h(v), v);
			}
		}
	}
	if (!done[t]) return null;
	const out: number[] = [];
	for (let i = t; i !== -1; i = prev[i]) out.push(i);
	return out.reverse();
}

class MinHeap {
	private keys: number[] = [];
	private vals: number[] = [];
	get size(): number {
		return this.vals.length;
	}
	push(k: number, v: number): void {
		const ks = this.keys;
		const vs = this.vals;
		let i = vs.length;
		ks.push(k);
		vs.push(v);
		while (i > 0) {
			const p = (i - 1) >> 1;
			if (ks[p] <= k) break;
			ks[i] = ks[p];
			vs[i] = vs[p];
			i = p;
		}
		ks[i] = k;
		vs[i] = v;
	}
	pop(): number {
		const ks = this.keys;
		const vs = this.vals;
		const top = vs[0];
		const k = ks.pop()!;
		const v = vs.pop()!;
		if (vs.length) {
			let i = 0;
			for (;;) {
				const l = 2 * i + 1;
				if (l >= vs.length) break;
				const r = l + 1;
				const c = r < vs.length && ks[r] < ks[l] ? r : l;
				if (ks[c] >= k) break;
				ks[i] = ks[c];
				vs[i] = vs[c];
				i = c;
			}
			ks[i] = k;
			vs[i] = v;
		}
		return top;
	}
}

/** Douglas-Peucker: keep the points that are more than tol from the simplified line. The ends stay. */
export function simplify(points: Pt[], tol: number): Pt[] {
	if (points.length <= 2) return points.slice();
	const keep = new Uint8Array(points.length);
	keep[0] = keep[points.length - 1] = 1;
	const stack: [number, number][] = [[0, points.length - 1]];
	while (stack.length) {
		const [a, b] = stack.pop()!;
		let far = -1;
		let farD = tol;
		for (let i = a + 1; i < b; i++) {
			const q = project(points[i], points[a], points[b]);
			const d = Math.hypot(points[i][0] - q[0], points[i][1] - q[1]);
			if (d > farD) {
				far = i;
				farD = d;
			}
		}
		if (far >= 0) {
			keep[far] = 1;
			stack.push([a, far], [far, b]);
		}
	}
	return points.filter((_, i) => keep[i]);
}

/**
 * Route the segment a-b along the lines. The result is straight when a click is not near a line, no route
 * exists, the route is a long detour, or a cap is hit.
 */
export function snapSegment(a: Pt, b: Pt, lines: Pt[][], opts: SnapOptions): SnapResult {
	const span = Math.hypot(b[0] - a[0], b[1] - a[1]);
	if (span < opts.tolerance || !lines.length) return straight(a, b);
	let g: Graph;
	try {
		g = buildGraph(lines, opts);
	} catch (err) {
		if (err instanceof TooBig) return straight(a, b);
		throw err;
	}
	if (opts.now() > opts.deadline) return straight(a, b);
	const ha = nearestEdge(g, a, opts.tolerance);
	const hb = nearestEdge(g, b, opts.tolerance);
	if (!ha || !hb) return straight(a, b);
	const s = attach(g, ha);
	const t = attach(g, hb);
	const route = s === t ? null : shortestPath(g, s, t, opts);
	if (!route) return straight(a, b);
	let length = 0;
	for (let i = 1; i < route.length; i++) {
		length += Math.hypot(g.xs[route[i]] - g.xs[route[i - 1]], g.ys[route[i]] - g.ys[route[i - 1]]);
	}
	if (length > opts.maxDetour * span + 2 * opts.tolerance) return straight(a, b);
	const raw: Pt[] = [a, ...route.map((i): Pt => [g.xs[i], g.ys[i]]), b];
	// A route along a straight road next to the clicks is no better than a straight segment.
	const bend = Math.max(
		...raw.map((p) => {
			const q = project(p, a, b);
			return Math.hypot(p[0] - q[0], p[1] - q[1]);
		})
	);
	if (bend <= opts.minBend) return straight(a, b);
	const path = simplify(raw, opts.simplify);
	return path.length > 2 ? { path, snapped: true } : straight(a, b);
}

/** Simplify a closed ring of [lon, lat] points until it has max points or fewer. The ring stays closed. */
export function capRing(ring: Pt[], max: number): Pt[] {
	if (ring.length <= max) return ring;
	const lat = ring.reduce((s, p) => s + p[1], 0) / ring.length;
	const k = Math.cos((lat * Math.PI) / 180);
	const flat: Pt[] = ring.map((p) => [p[0] * k, p[1]]);
	let tol = 1e-6;
	let keep = ring;
	for (let i = 0; i < 40 && keep.length > max; i++) {
		const out = simplify(flat, tol);
		keep = out.map((p): Pt => [p[0] / k, p[1]]);
		tol *= 2;
	}
	return keep;
}
