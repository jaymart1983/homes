// Path rules of the app shell (AIR-PLAN S2). The map is the only main view.
// Each other app path is a page in the page frame, with Cancel and OK back to the map.

/** True for the map view. The map shows the AiR dock and the Profile button. */
export function isMapPath(pathname: string): boolean {
	return pathname === '/' || pathname === '';
}

const TITLES: [string, string][] = [
	['/profile', 'Profile'],
	['/mortgage', 'Mortgage'],
	['/feed', 'Feed'],
	['/admin', 'Admin'],
	['/settings', 'Settings'],
	['/listing', 'Photos'],
	['/car', 'Car'],
	['/e', 'Event'],
	['/p', 'Place']
];

/** The default frame title of an app path. */
export function frameTitle(pathname: string): string {
	for (const [prefix, name] of TITLES) {
		if (pathname === prefix || pathname.startsWith(prefix + '/')) return name;
	}
	return 'Scout Guide';
}

/** True for a page with no page frame: the File page /file/<id> (round 4). It fills the whole window. */
export function isBarePath(pathname: string): boolean {
	return pathname.startsWith('/file/');
}
