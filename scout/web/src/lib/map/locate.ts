// "Locate me" on the map (owner, 2026-11-19): a round button under the zoom buttons.
// - A tap asks the browser for the location. The request must come from the tap.
// - The map moves to the location at street zoom with the map padding of the page (MapView.svelte).
// - A blue dot (the dot of lib/drive/mapDrive.ts, with no heading chevron) marks the location.
//   It stays until the page loads again. Each tap moves it to the new location.
// - A refused permission or a failure shows a short note next to the button for 4 s.
// Owner, 2026-11-19: the button also controls "Drive with me" (lib/drive/driving.svelte.ts).
// - A long press (HOLD_MS, touch or mouse) or a right-click starts Drive. A long press never also does the tap.
// - While Drive is on, the button shows a Stop icon. A tap stops Drive.
// - While Drive is paused, the button shows the Locate icon. A tap continues Drive.
// - While Drive is on or paused, the drive marker (lib/drive/mapDrive.ts) shows the location. This dot hides.
import * as maplibregl from 'maplibre-gl';
import type { DriveState } from '../drive/driving.svelte';
import { haloPx, locationDot } from '../drive/mapDrive';

/** The zoom of a move from a far view. A view at this zoom or nearer keeps its zoom. */
export const LOCATE_ZOOM = 16;
const NEAR_ZOOM = 15;
const NOTE_MS = 4000;
/** The time of a long press that starts Drive (ms). */
export const HOLD_MS = 500;
export const LOCATE_LABEL = 'Zoom to my location. Hold to drive.';
export const STOP_LABEL = 'Stop driving';
export const RESUME_LABEL = 'Follow me again';

/** The Drive actions of the button. */
export type DriveAction = 'start' | 'stop' | 'resume';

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

/** The label of the button for each Drive state. */
export function locateLabel(drive: DriveState): string {
	return drive === 'on' ? STOP_LABEL : drive === 'paused' ? RESUME_LABEL : LOCATE_LABEL;
}

/** The Drive action of a tap. null: the tap asks for the location. */
export function tapAction(drive: DriveState): DriveAction | null {
	return drive === 'on' ? 'stop' : drive === 'paused' ? 'resume' : null;
}

/** The Drive action of a long press. null: no action (Drive is on). */
export function holdAction(drive: DriveState): DriveAction | null {
	return drive === 'off' ? 'start' : drive === 'paused' ? 'resume' : null;
}

export class LocateControl implements maplibregl.IControl {
	private map: maplibregl.Map | null = null;
	private box: HTMLElement | null = null;
	private button: HTMLButtonElement | null = null;
	private note: HTMLElement | null = null;
	private noteTimer: ReturnType<typeof setTimeout> | null = null;
	private busy = false;
	private drive: DriveState = 'off';
	private holdTimer: ReturnType<typeof setTimeout> | null = null;
	/** True while a finger or the main mouse button is down on the button. */
	private pressing = false;
	/** True when the long press of this press started its action. */
	private held = false;
	/** True when the next click comes from a long press. That click does nothing. */
	private eatClick = false;
	private readonly marker: maplibregl.Marker;
	private readonly halo: HTMLElement;
	private readonly onZoom = () => this.sizeHalo();

	/**
	 * move: the page moves the map to the center at the zoom with its padding.
	 * ondrive: the page starts, stops or continues Drive.
	 */
	constructor(
		private readonly move: (center: [number, number], zoom: number) => void,
		private readonly ondrive: (action: DriveAction) => void = () => {}
	) {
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
		b.dataset.testid = 'locate-me';
		const icon = document.createElement('span');
		icon.className = 'maplibregl-ctrl-icon';
		icon.setAttribute('aria-hidden', 'true');
		b.append(icon);
		b.addEventListener('pointerdown', (e) => this.press(e));
		for (const kind of ['pointerup', 'pointercancel', 'pointerleave'] as const) b.addEventListener(kind, () => this.release());
		b.addEventListener('contextmenu', (e) => {
			// No browser menu. A right-click on a computer starts Drive. A long touch can also send this event.
			e.preventDefault();
			if (this.pressing) this.hold();
			else if (!this.eatClick) this.act(holdAction(this.drive));
		});
		b.addEventListener('click', () => {
			if (this.eatClick) {
				this.eatClick = false;
				return;
			}
			const action = tapAction(this.drive);
			if (action) this.ondrive(action);
			else this.locate();
		});
		box.append(b);
		this.box = box;
		this.button = b;
		map.on('zoom', this.onZoom);
		this.setDrive(this.drive);
		return box;
	}

	onRemove(): void {
		this.map?.off('zoom', this.onZoom);
		if (this.noteTimer) clearTimeout(this.noteTimer);
		this.release();
		this.marker.remove();
		this.box?.remove();
		this.map = null;
	}

	/** Show the Drive state on the button: the Stop icon while Drive is on. The dot hides while Drive is on or paused. */
	setDrive(drive: DriveState): void {
		this.drive = drive;
		const b = this.button;
		if (b) {
			const label = locateLabel(drive);
			b.title = label;
			b.setAttribute('aria-label', label);
			b.dataset.drive = drive;
			b.classList.toggle('scout-locate-stop', drive === 'on');
		}
		if (drive !== 'off') {
			this.marker.remove();
			b?.classList.remove('maplibregl-ctrl-geolocate-active');
		} else if (lastFix) this.show(lastFix);
	}

	/** Keep the last Drive location. The dot shows there when Drive stops. */
	setFix(pos: [number, number], accuracy: number | null): void {
		lastFix = { pos, accuracy };
	}

	private press(e: PointerEvent): void {
		if (e.pointerType === 'mouse' && e.button !== 0) return;
		this.release();
		this.pressing = true;
		this.held = false;
		this.eatClick = false;
		this.holdTimer = setTimeout(() => this.hold(), HOLD_MS);
	}

	private release(): void {
		this.pressing = false;
		if (this.holdTimer) clearTimeout(this.holdTimer);
		this.holdTimer = null;
	}

	/** The long press of the current press. It runs one time. The click of the same press does nothing. */
	private hold(): void {
		if (this.holdTimer) clearTimeout(this.holdTimer);
		this.holdTimer = null;
		if (this.held) return;
		this.held = true;
		this.eatClick = true;
		this.act(holdAction(this.drive));
	}

	private act(action: DriveAction | null): void {
		if (action) this.ondrive(action);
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
				// Drive can start while the request waits. The drive marker then shows the location.
				if (this.drive !== 'off') return;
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
