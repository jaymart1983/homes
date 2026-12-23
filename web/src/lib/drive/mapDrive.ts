// "Drive with me" on the map (owner, 2026-11-18): the location marker, the side tags and the drive camera.
// - The location marker is a blue dot with a white ring and a soft accuracy halo. A chevron shows the direction of
//   travel while the car moves. The marker is an HTML marker, so it shows above each map layer at each zoom.
// - Each listing of a side column gets a small tag "L" or "R" under its pill, in the color of its column.
// - The camera follows the car. The map bearing is the heading (heading-up). The map padding
//   (lib/drive/layout.ts) puts the car in the middle of the free width, low in the free height.
// - Owner, 2026-11-19: a paused Drive (view.follow false) moves the marker only. The camera stays and the side tags go.
//   The next follow goes back to street zoom.
// - stop() removes the markers and turns the map back to north-up.
import * as maplibregl from 'maplibre-gl';
import { freeCenter, type Insets } from '../map/camera';
import type { DriveView } from './layout';

/** The street zoom at the start of a drive. */
export const DRIVE_ZOOM = 16;
/** The time of each follow move (ms). About the time between two GPS fixes. */
const FOLLOW_MS = 900;
/** The most follow moves after one GPS fix when page moves stop them. */
const MAX_RETRIES = 4;
/** The colors of the side columns and of the side tags. */
export const SIDE_COLOR = { left: '#7c3aed', right: '#0d9488' } as const;
const DOT = '#1a73e8';
const DOT_PX = 18;
const HALO_MAX_PX = 400;

function el(tag: string, css: string): HTMLElement {
	const e = document.createElement(tag);
	e.style.cssText = css;
	return e;
}

/** Meters for each CSS pixel at the latitude and the zoom (512 px tiles). */
function metersPerPixel(lat: number, zoom: number): number {
	return (40_075_016.686 * Math.cos((lat * Math.PI) / 180)) / (512 * 2 ** zoom);
}

/**
 * The blue location dot: a 44 px frame with the accuracy halo and the dot with a white ring.
 * The drive marker and the "Locate me" marker (lib/map/locate.ts) use it.
 */
export function locationDot(): { root: HTMLElement; halo: HTMLElement; dot: HTMLElement } {
	// MapLibre gives the marker element position: absolute. The parts inside use it as their frame.
	const root = el('div', 'width:44px;height:44px;pointer-events:none;z-index:5');
	const halo = el(
		'div',
		`position:absolute;left:50%;top:50%;width:0;height:0;transform:translate(-50%,-50%);border-radius:50%;background:${DOT}26;border:1px solid ${DOT}55`
	);
	const dot = el(
		'div',
		`position:absolute;left:50%;top:50%;width:${DOT_PX}px;height:${DOT_PX}px;transform:translate(-50%,-50%);border-radius:50%;background:${DOT};border:3px solid #fff;box-sizing:border-box;box-shadow:0 1px 4px rgb(0 0 0 / 0.45)`
	);
	root.append(halo, dot);
	return { root, halo, dot };
}

/** The size of the accuracy halo in CSS pixels: the accuracy circle, from the dot size up to a limit. */
export function haloPx(accuracy: number, lat: number, zoom: number): number {
	return Math.round(Math.min(HALO_MAX_PX, Math.max(DOT_PX, (2 * accuracy) / metersPerPixel(lat, zoom))));
}

export class DriveMapLayer {
	readonly map: maplibregl.Map;
	private readonly root: HTMLElement;
	private readonly halo: HTMLElement;
	private readonly chevron: HTMLElement;
	private readonly marker: maplibregl.Marker;
	private tags = new Map<number, { side: string; marker: maplibregl.Marker }>();
	private view: DriveView | null = null;
	private first = true;
	/** True until the map reaches the street zoom. A padding ease of the page can stop the first zoom move. */
	private wantZoom = true;
	private retry: ReturnType<typeof setTimeout> | null = null;
	private readonly padding: () => Insets;
	private readonly onZoom = () => this.sizeHalo();
	private retries = 0;
	/**
	 * True while a finger or a mouse button is down on the map. A press stops the follow move. The camera then does
	 * not move, so that the press can become a drag of the person (a drag pauses Drive).
	 */
	private pressed = false;
	private readonly onPress = () => {
		this.pressed = true;
		if (this.retry) clearTimeout(this.retry);
		this.retry = null;
	};
	private readonly onRelease = () => {
		this.pressed = false;
	};
	/**
	 * A move of the page (for example a padding ease after a panel change) can stop the follow move. It keeps the
	 * center point of that moment. When the map is still and the car is not at its place, follow again.
	 * A move of a person is left alone. The next GPS fix follows again.
	 */
	private readonly onMoveEnd = (e: { originalEvent?: unknown }) => {
		if (this.wantZoom && this.map.getZoom() >= DRIVE_ZOOM - 0.05) this.wantZoom = false;
		if (e.originalEvent || this.pressed || !this.view?.follow || this.onTarget() || this.retries >= MAX_RETRIES) return;
		if (this.retry) clearTimeout(this.retry);
		this.retry = setTimeout(() => {
			this.retry = null;
			if (this.pressed || !this.view?.follow || this.map.isMoving() || this.onTarget()) return;
			this.retries++;
			this.follow();
		}, 60);
	};

	/** padding: the current map padding of the page (lib/drive/layout.ts). */
	constructor(map: maplibregl.Map, padding: () => Insets) {
		this.map = map;
		this.padding = padding;
		const { root, halo, dot } = locationDot();
		this.root = root;
		this.root.dataset.testid = 'drive-location';
		this.halo = halo;
		// The chevron points to the top of the marker. The marker turns with the map, so it points along the heading.
		this.chevron = el(
			'div',
			`position:absolute;left:50%;top:-4px;width:0;height:0;transform:translateX(-50%);border-left:9px solid transparent;border-right:9px solid transparent;border-bottom:14px solid ${DOT};filter:drop-shadow(0 0 1.5px #fff) drop-shadow(0 0 1px #fff);display:none`
		);
		this.chevron.dataset.testid = 'drive-heading';
		this.root.insertBefore(this.chevron, dot);
		this.marker = new maplibregl.Marker({ element: this.root, rotationAlignment: 'map', pitchAlignment: 'map' });
		map.on('zoom', this.onZoom);
		map.on('moveend', this.onMoveEnd);
		map.on('mousedown', this.onPress);
		map.on('touchstart', this.onPress);
		// The release can be outside the map. So listen on the window.
		window.addEventListener('pointerup', this.onRelease, true);
		window.addEventListener('pointercancel', this.onRelease, true);
	}

	update(v: DriveView): void {
		const m = this.map;
		this.view = v;
		this.marker.setLngLat(v.pos).setRotation(v.heading ?? 0);
		if (!this.marker.getElement().isConnected) this.marker.addTo(m);
		this.chevron.style.display = v.heading === null ? 'none' : 'block';
		this.root.dataset.heading = v.heading === null ? '' : String(Math.round(v.heading));
		this.sizeHalo();
		this.retries = 0;
		if (!v.follow) {
			// Paused: the person moves the map. The camera stays. The next follow goes back to street zoom.
			if (this.retry) clearTimeout(this.retry);
			this.retry = null;
			this.setTags([]);
			this.wantZoom = true;
			this.first = true;
			return;
		}
		this.setTags(v.sides);
		if (!this.pressed) this.follow();
	}

	/** Move the map to the car with the bearing of the view. */
	private follow(): void {
		const m = this.map;
		const v = this.view!;
		if (this.wantZoom && m.getZoom() >= DRIVE_ZOOM - 0.05) this.wantZoom = false;
		if (this.wantZoom) {
			// A padding ease of the page stops a zoom animation part of the way. A jump cannot stop. The follow eases continue after it.
			m.jumpTo({ center: v.pos, bearing: v.bearing, padding: this.padding(), zoom: DRIVE_ZOOM });
			this.wantZoom = false;
			this.first = false;
			return;
		}
		m.easeTo({
			center: v.pos,
			bearing: v.bearing,
			padding: this.padding(),
			...(this.wantZoom ? { zoom: DRIVE_ZOOM } : {}),
			duration: this.first ? 800 : FOLLOW_MS,
			easing: this.first ? undefined : (t: number) => t,
			essential: true
		});
		this.first = false;
	}

	/** True when the map shows the car at its place with the bearing and the zoom of the drive. */
	private onTarget(): boolean {
		const m = this.map;
		const v = this.view;
		if (!v || this.wantZoom) return false;
		const canvas = m.getCanvas();
		const [cx, cy] = freeCenter([canvas.clientWidth, canvas.clientHeight], this.padding());
		const p = m.project(v.pos);
		const turn = Math.abs(((m.getBearing() - v.bearing + 540) % 360) - 180);
		return Math.hypot(p.x - cx, p.y - cy) < 6 && turn < 1;
	}

	/** Remove the markers. Turn the map back to north-up. */
	stop(): void {
		this.map.off('zoom', this.onZoom);
		this.map.off('moveend', this.onMoveEnd);
		this.map.off('mousedown', this.onPress);
		this.map.off('touchstart', this.onPress);
		window.removeEventListener('pointerup', this.onRelease, true);
		window.removeEventListener('pointercancel', this.onRelease, true);
		if (this.retry) clearTimeout(this.retry);
		this.marker.remove();
		for (const t of this.tags.values()) t.marker.remove();
		this.tags.clear();
		if (this.map.getBearing() !== 0) this.map.easeTo({ bearing: 0, duration: 600, essential: true });
	}

	private sizeHalo(): void {
		const v = this.view;
		if (!v || v.accuracy === null) {
			this.halo.style.width = this.halo.style.height = '0';
			return;
		}
		this.halo.style.width = this.halo.style.height = `${haloPx(v.accuracy, v.pos[1], this.map.getZoom())}px`;
	}

	private setTags(sides: DriveView['sides']): void {
		const want = new Set(sides.map((s) => s.id));
		for (const [id, t] of this.tags) {
			if (!want.has(id) || sides.find((s) => s.id === id)?.side !== t.side) {
				t.marker.remove();
				this.tags.delete(id);
			}
		}
		for (const s of sides) {
			if (this.tags.has(s.id)) continue;
			const tag = el(
				'div',
				`width:18px;height:18px;border-radius:50%;background:${SIDE_COLOR[s.side]};color:#fff;border:2px solid #fff;box-sizing:border-box;font:700 10px/14px system-ui,sans-serif;text-align:center;box-shadow:0 1px 3px rgb(0 0 0 / 0.4);pointer-events:none`
			);
			tag.textContent = s.side === 'left' ? 'L' : 'R';
			tag.dataset.testid = 'drive-side-tag';
			tag.dataset.id = String(s.id);
			tag.dataset.side = s.side;
			// Anchor at the top: the tag shows under the listing point. The pill shows above the point.
			const marker = new maplibregl.Marker({ element: tag, anchor: 'top', offset: [0, 3] }).setLngLat([s.lon, s.lat]).addTo(this.map);
			this.tags.set(s.id, { side: s.side, marker });
		}
	}
}
