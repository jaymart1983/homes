// Car app (AA-01): the car code is a device token with the scope near:read (scout/scout/auth/device_tokens.py).
// The pair links carry the code in the URL fragment only. A fragment is not sent to a server.

export interface CarToken {
	id: number;
	label: string;
	scope: string;
	created_at: string;
	last_used_at: string | null;
	expires_at: string;
}

export interface NewCarToken extends CarToken {
	token: string;
	qr_url: string;
	phone_url: string;
}

const CODE = /^sgd_[A-Za-z0-9_-]{43}$/;
/** The Android app handles this scheme (scout/mobile/android/car, PairActivity). */
export const PHONE_SCHEME = 'net.scoutguide.app.car';

/** Return the car code of a URL fragment ("#sgd_..."), or null. */
export function codeFromHash(hash: string): string | null {
	const value = hash.startsWith('#') ? hash.slice(1) : hash;
	return CODE.test(value) ? value : null;
}

/** The link that opens the setup screen of the Scout Android app. */
export function phoneLink(code: string): string | null {
	return CODE.test(code) ? `${PHONE_SCHEME}://pair#${code}` : null;
}

/** QR code as one SVG path. Quiet zone of 4 modules on each side, as the QR standard requires. */
export function qrPath(size: number, data: boolean[][]): { box: number; d: string } {
	const quiet = 4;
	let d = '';
	for (let y = 0; y < size; y++) {
		for (let x = 0; x < size; x++) {
			if (data[y][x]) d += `M${x + quiet} ${y + quiet}h1v1h-1z`;
		}
	}
	return { box: size + 2 * quiet, d };
}
