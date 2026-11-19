// "Locate me" on the map (owner, 2026-11-19): a round button under the zoom buttons.
// - A tap asks the browser for the location. The request must come from the tap.
// - The map moves to the location at street zoom with the map padding of the page (MapView.svelte).
// - A blue dot (the dot of lib/drive/mapDrive.ts, with no heading chevron) marks the location.
//   It stays until the page loads again. Each tap moves it to the new location.
// - A refused permission or a failure shows a short note next to the button for 4 s.
import * as maplibregl from 'maplibre-gl';
import { haloPx, locationDot } from '../drive/mapDrive';

/** The zoom of a move from a far view. A view at this zoom or nearer keeps its zoom. */
export const LOCATE_ZOOM = 16;
const NEAR_ZOOM = 15;
const NOTE_MS = 4000;
export const LOCATE_LABEL = 'Zoom to my location';

type Fix = { pos: [number, number]; accuracy: number | null };

/** The last location of this page. A new map after a lost context shows it again. */
let lastFix: Fix | null = null;

/** The short note for a failed location request. */
export function locateError(e: Pick<GeolocationPositionError, 'code'> | null): string {
	if (!e) return 'No location on this device';
	if (e.code === 1) return 'Location access is off';
	if (e.code === 3) return 'Location timed out';
	return 'Location not found';
}

/** The zoom of the move: street zoom from a far view, else the current zoom. */
export function locateZoom(current: number): number {
	return current >= NEAR_ZOOM ? current : LOCATE_ZOOM;
}

export class LocateControl implements maplibregl.IControl {
	private map: maplibregl.Map | null = null;
	private box: HTMLElement | null = null;
	private button: HTMLButtonElement | null = null;
	private note: HTMLElement | null = null;
	private noteTimer: ReturnType<typeof setTimeout> | null = null;
	private busy = false;
	private readonly marker: maplibregl.Marker;
	private readonly halo: HTMLElement;
	private readonly onZoom = () => this.sizeHalo();

	/** move: the page moves the map to the center at the zoom with its padding. */
	constructor(private readonly move: (center: [number, number], zoom: number) => void) {
		const { root, halo } = locationDot();
		root.dataset.testid = 'locate-dot';
		this.halo = halo;
		this.marker = new maplibregl.Marker({ element: root });
	}

	onAdd(map: maplibregl.Map): HTMLElement {
		this.map = map;
		const box = document.createElement('div');
		box.className = 'maplibregl-ctrl maplibregl-ctrl-group scout-locate';
		const b = document.createElement('button');
		b.type = 'button';
		b.className = 'maplibregl-ctrl-geolocate';
		b.title = LOCATE_LABEL;
		b.setAttribute('aria-label', LOCATE_LABEL);
		b.dataset.testid = 'locate-me';
		const icon = document.createElement('span');
		icon.className = 'maplibregl-ctrl-icon';
		icon.setAttribute('aria-hidden', 'true');
		b.append(icon);
		b.addEventListener('click', () => this.locate());
		box.append(b);
		this.box = box;
		this.button = b;
		map.on('zoom', this.onZoom);
		if (lastFix) this.show(lastFix);
		return box;
	}

	onRemove(): void {
		this.map?.off('zoom', this.onZoom);
		if (this.noteTimer) clearTimeout(this.noteTimer);
		this.marker.remove();
		this.box?.remove();
		this.map = null;
	}

	/** Ask for the location. This must run in the tap handler, so that the browser can show its prompt. */
	private locate(): void {
		if (this.busy) return;
		const geo = typeof navigator !== 'undefined' ? navigator.geolocation : undefined;
		if (!geo) {
			this.fail(null);
			return;
		}
		this.busy = true;
		this.button?.classList.add('maplibregl-ctrl-geolocate-waiting');
		geo.getCurrentPosition(
			(p) => {
				this.done();
				const fix: Fix = { pos: [p.coords.longitude, p.coords.latitude], accuracy: Number.isFinite(p.coords.accuracy) ? p.coords.accuracy : null };
				lastFix = fix;
				this.show(fix);
				if (this.map) this.move(fix.pos, locateZoom(this.map.getZoom()));
			},
			(e) => {
				this.done();
				this.fail(e);
			},
			{ enableHighAccuracy: true, timeout: 15_000, maximumAge: 10_000 }
		);
	}

	private done(): void {
		this.busy = false;
		this.button?.classList.remove('maplibregl-ctrl-geolocate-waiting');
	}

	private show(fix: Fix): void {
		if (!this.map) return;
		this.marker.setLngLat(fix.pos);
		if (!this.marker.getElement().isConnected) this.marker.addTo(this.map);
		this.button?.classList.add('maplibregl-ctrl-geolocate-active');
		this.sizeHalo();
	}

	private sizeHalo(): void {
		const f = lastFix;
		const px = f && f.accuracy !== null && this.map ? haloPx(f.accuracy, f.pos[1], this.map.getZoom()) : 0;
		this.halo.style.width = this.halo.style.height = `${px}px`;
	}

	/** Show the short note next to the button. It goes away after NOTE_MS. */
	private fail(e: GeolocationPositionError | null): void {
		if (!this.box) return;
		this.note?.remove();
		const note = document.createElement('span');
		note.className = 'scout-locate-note';
		note.setAttribute('role', 'alert');
		note.dataset.testid = 'locate-error';
		note.textContent = locateError(e);
		this.box.append(note);
		this.note = note;
		if (this.noteTimer) clearTimeout(this.noteTimer);
		this.noteTimer = setTimeout(() => {
			note.remove();
			if (this.note === note) this.note = null;
		}, NOTE_MS);
	}
}
