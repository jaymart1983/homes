// Tests of the iPhone project files and the Capacitor configuration (MOB-02). No Xcode is necessary.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, symlinkSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { APP_ID, APP_ORIGIN, USER_AGENT_MARK, buildConfig, shellMode } from '../capacitor.config.ts';
import { DEEP_LINK_FORMS } from '../src/links.ts';
// @ts-expect-error The script is plain JavaScript without type declarations.
import { nextBuildNumber, readBuildNumbers, setBuildNumber } from '../scripts/ios-build-number.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const read = (p: string) => readFileSync(join(root, p), 'utf8');
const IOS = 'ios/App/App';

test('Capacitor version decision: every Capacitor package is 8.6.0 or a matching 8.x plugin', () => {
	const pkg = JSON.parse(read('package.json')) as { dependencies: Record<string, string>; devDependencies: Record<string, string> };
	const all = { ...pkg.dependencies, ...pkg.devDependencies };
	for (const name of ['@capacitor/core', '@capacitor/cli', '@capacitor/ios']) assert.equal(all[name], '8.6.0', name);
	for (const [name, version] of Object.entries(all)) {
		assert.match(version, /^\d+\.\d+\.\d+$/, `${name} has an exact pin`);
		if (name.startsWith('@capacitor/')) assert.ok(version.startsWith('8.'), `${name} is a Capacitor 8 package`);
	}
	assert.match(read('capacitor.config.ts'), /Capacitor version decision/);
});

test('remote mode loads the app origin with the local error page and no cleartext', () => {
	const c = buildConfig('remote');
	assert.equal(c.appId, APP_ID);
	assert.equal(c.server?.url, APP_ORIGIN);
	assert.equal(c.server?.errorPath, 'offline.html');
	assert.equal(c.server?.cleartext, false);
	assert.equal(c.server?.allowNavigation, undefined, 'no extra hosts in the web view');
	assert.equal(c.appendUserAgent, USER_AGENT_MARK);
	assert.equal(c.webDir, 'www');
});

test('bundled mode has no server.url', () => {
	const c = buildConfig('bundled');
	assert.equal(c.server, undefined);
	assert.equal(c.webDir, '../web/build');
});

test('shellMode accepts only remote or bundled', () => {
	assert.equal(shellMode(undefined), 'remote');
	assert.equal(shellMode(''), 'remote');
	assert.equal(shellMode('bundled'), 'bundled');
	assert.throws(() => shellMode('dev'));
});

test('the local pages exist and load no outside script', () => {
	const offline = read('www/offline.html');
	assert.match(offline, /<script src="offline.js"><\/script>/);
	assert.doesNotMatch(offline, /<script[^>]+src="https?:/);
	assert.match(offline, /connect-src https:\/\/app\.scoutguide\.net/);
	assert.match(read('www/index.html'), /offline\.html/);
});

test('the universal link document of the server covers each deep link form', () => {
	// The route of DL-01 (scout/scout/api/wellknown.py) is the only source of the AASA document.
	// The shell has no copy. The owner sets the app ID with SCOUT_IOS_APP_IDS.
	const py = readFileSync(join(root, '..', 'scout', 'api', 'wellknown.py'), 'utf8');
	const m = /^LINK_PATTERNS = \(([^)]*)\)/m.exec(py);
	assert.ok(m, 'wellknown.py has LINK_PATTERNS');
	const patterns = [...(m[1] ?? '').matchAll(/"([^"]+)"/g)].map((x) => x[1] ?? '');
	assert.ok(patterns.length > 0);
	for (const f of DEEP_LINK_FORMS) {
		const prefix = f.form.split('<')[0] ?? '';
		const covered = patterns.some((p) => (p.endsWith('*') ? prefix.startsWith(p.slice(0, -1)) : p === prefix));
		assert.ok(covered, `LINK_PATTERNS covers ${f.form}`);
	}
	// The document includes no path that the shell refuses to open as a view.
	for (const p of patterns) {
		assert.doesNotMatch(p, /^\/(api|mcp|oauth|auth|\.well-known|healthz|img|tiles)(\/|\*|$)/, p);
		const covered = DEEP_LINK_FORMS.some((f) => {
			const prefix = f.form.split('<')[0] ?? '';
			return p.endsWith('*') ? prefix === p.slice(0, -1) : prefix === p;
		});
		assert.ok(covered, `the shell opens ${p}`);
	}
	assert.match(py, /^IOS_ENV = "SCOUT_IOS_APP_IDS"$/m);
	assert.throws(() => read('ios/apple-app-site-association.json'), 'the shell keeps no unused AASA copy');
});

test('the owner documents name the setting that the server reads', () => {
	const runbook = readFileSync(join(root, '..', 'ops', 'runbooks', 'mobile-ios.md'), 'utf8');
	const contract = readFileSync(join(root, '..', 'contracts', 'mobile-shell.json'), 'utf8');
	for (const [name, text] of [['mobile-ios.md', runbook], ['mobile-shell.json', contract]] as const) {
		assert.doesNotMatch(text, /SCOUT_APPLE_TEAM_ID/, `${name} names no setting that the server does not read`);
		assert.match(text, /SCOUT_IOS_APP_IDS/, name);
	}
	assert.match(runbook, new RegExp(`SCOUT_IOS_APP_IDS=<Team ID>\\.${APP_ID.replaceAll('.', '\\.')}`));
});

test('the Swift test script fails in CI when swiftc is missing', () => {
	// Review finding: the script gave exit code 0 on a CI runner with no swiftc, so the job passed with no test.
	const bin = mkdtempSync(join(tmpdir(), 'scout-noswift-'));
	try {
		// A PATH with dirname only: no swiftc and no docker.
		symlinkSync('/usr/bin/dirname', join(bin, 'dirname'));
		const run = (env: Record<string, string>) => {
			try {
				execFileSync('/bin/bash', [join(root, 'tests/swift/run.sh')], { env: { PATH: bin, ...env }, stdio: 'pipe' });
				return { code: 0, err: '' };
			} catch (e) {
				const x = e as { status: number; stderr: Buffer };
				return { code: x.status, err: String(x.stderr) };
			}
		};
		const ci = run({ CI: 'true' });
		assert.equal(ci.code, 1);
		assert.match(ci.err, /FAILED: swiftc is not installed/);
		assert.equal(run({ SCOUT_SWIFT_REQUIRED: '1' }).code, 1);
		assert.equal(run({ CI: 'true', SCOUT_SWIFT_IMAGE: 'swift:x' }).code, 1, 'an image without Docker also fails');
		assert.equal(run({}).code, 0, 'a local run without swiftc is a skip');
	} finally {
		rmSync(bin, { recursive: true, force: true });
	}
	const ci = readFileSync(join(root, '..', 'ops', 'ci', 'mobile.sh'), 'utf8');
	assert.match(ci, /^SWIFT_IMAGE="swift:\d+\.\d+\.\d+-noble@sha256:[0-9a-f]{64}"$/m, 'the CI image has a digest pin');
	assert.match(ci, /CI:-\}" == "true" \]\]; then\n  export SCOUT_SWIFT_IMAGE=/);
});

test('entitlements: APNs and the universal link domain', () => {
	const ent = read(`${IOS}/App.entitlements`);
	assert.match(ent, /<key>aps-environment<\/key>\s*<string>development<\/string>/);
	assert.match(ent, /<string>applinks:app\.scoutguide\.net<\/string>/);
});

test('Info.plist: name, location text, export compliance, build number from the project', () => {
	const plist = read(`${IOS}/Info.plist`);
	assert.match(plist, /<key>CFBundleDisplayName<\/key>\s*<string>Scout Guide<\/string>/);
	assert.match(plist, /<key>NSLocationWhenInUseUsageDescription<\/key>\s*<string>[^<]{20,}<\/string>/);
	assert.match(plist, /<key>ITSAppUsesNonExemptEncryption<\/key>\s*<false\/>/);
	assert.match(plist, /<key>CFBundleVersion<\/key>\s*<string>\$\(CURRENT_PROJECT_VERSION\)<\/string>/);
	assert.doesNotMatch(plist, /armv7/);
});

test('Xcode project: Scout sources, entitlements, bundle id and a dated build number', () => {
	const pbx = read('ios/App/App.xcodeproj/project.pbxproj');
	for (const f of ['ScoutBridgeViewController.swift', 'ScoutShellPlugin.swift', 'ScoutLinkPolicy.swift', 'ScoutNavigationProxy.swift']) {
		assert.match(pbx, new RegExp(`${f} in Sources \\*/,`), `${f} is in the Sources phase`);
	}
	assert.equal(pbx.match(/CODE_SIGN_ENTITLEMENTS = App\/App\.entitlements;/g)?.length, 2);
	assert.equal(pbx.match(/PRODUCT_BUNDLE_IDENTIFIER = net\.scoutguide\.app;/g)?.length, 2);
	assert.doesNotMatch(pbx, /DEVELOPMENT_TEAM = [A-Z0-9]+;/, 'the team id is set by the owner, not in the repository');
	const numbers: string[] = readBuildNumbers(pbx);
	assert.equal(new Set(numbers).size, 1);
	assert.match(numbers[0] ?? '', /^\d{10}$/);
});

test('the storyboard and the scene delegate use ScoutBridgeViewController', () => {
	assert.match(read(`${IOS}/Base.lproj/Main.storyboard`), /customClass="ScoutBridgeViewController" customModule="App"/);
	assert.match(read(`${IOS}/SceneDelegate.swift`), /rootViewController = ScoutBridgeViewController\(\)/);
	assert.match(read(`${IOS}/AppDelegate.swift`), /capacitorDidRegisterForRemoteNotifications/);
	assert.match(read(`${IOS}/AppDelegate.swift`), /capacitorDidFailToRegisterForRemoteNotifications/);
	assert.match(read(`${IOS}/ScoutBridgeViewController.swift`), /forResource: "scout-shell", withExtension: "js", subdirectory: "public"/);
	assert.match(read(`${IOS}/ScoutBridgeViewController.swift`), /registerPluginInstance\(ScoutShellPlugin\(\)\)/);
	// HTTP 5xx of the app server: the proxy stands before the Capacitor delegate and the controller keeps it.
	const vc = read(`${IOS}/ScoutBridgeViewController.swift`);
	assert.match(vc, /private var navigationProxy: ScoutNavigationProxy\?/);
	assert.match(vc, /ScoutNavigationProxy\(inner: capacitorDelegate, errorURL: errorURL\)/);
	assert.match(vc, /navigationProxy = proxy\n\s*webView\.navigationDelegate = proxy/);
	const proxy = read(`${IOS}/ScoutNavigationProxy.swift`);
	assert.match(proxy, /ScoutLinkPolicy\.showsErrorPage\(isMainFrame: navigationResponse\.isForMainFrame/);
	assert.doesNotMatch(proxy, /^import (UIKit|Capacitor)/m, 'the proxy compiles on a Mac without Xcode');
});

test('ios-build-number: the date form and the order', () => {
	assert.equal(nextBuildNumber('1', '2026-11-14'), '2026111401');
	assert.equal(nextBuildNumber('2026111401', '2026-11-14'), '2026111402');
	assert.equal(nextBuildNumber('2026111402', '2026-11-20'), '2026112001');
	assert.throws(() => nextBuildNumber('2026111499', '2026-11-14'));
	assert.throws(() => nextBuildNumber('2026120101', '2026-11-14'));
	assert.throws(() => nextBuildNumber('1', '14.11.2026'));
	const text = 'A CURRENT_PROJECT_VERSION = 1;\nB CURRENT_PROJECT_VERSION = 1;';
	assert.deepEqual(readBuildNumbers(setBuildNumber(text, '2026111401')), ['2026111401', '2026111401']);
});

test('the built shell script is a classic script with no import or export', () => {
	execFileSync(process.execPath, [join(root, 'scripts/build-shell.mjs')], { stdio: 'pipe' });
	for (const f of ['www/scout-shell.js', 'www/offline.js']) {
		const js = read(f);
		assert.doesNotMatch(js, /^\s*(import|export)\s/m, `${f} has no module syntax`);
		assert.doesNotMatch(js, /innerHTML|outerHTML|insertAdjacentHTML/, `${f} sets no HTML`);
		assert.doesNotMatch(js, /https?:\/\/(?!app\.scoutguide\.net)[a-z0-9.-]+\.[a-z]{2,}/i, `${f} names no other host`);
	}
});

test('the badge method exists in both native plugins with the same limits as the shell script', () => {
	const swift = read(`${IOS}/ScoutShellPlugin.swift`);
	assert.match(swift, /CAPPluginMethod\(name: "setBadge", returnType: CAPPluginReturnPromise\)/);
	assert.match(swift, /@objc func setBadge\(_ call: CAPPluginCall\)/);
	assert.match(swift, /static let maxBadge = 9999\b/);
	assert.match(swift, /static let filesThreadPrefixes = \["file\.", "air\."\]/);
	const java = read('android/app/src/main/java/net/scoutguide/app/ScoutShellPlugin.java');
	assert.match(java, /@PluginMethod\s+public void setBadge\(PluginCall call\)/);
	const badge = read('android/app/src/main/java/net/scoutguide/app/BadgePush.java');
	assert.match(badge, /MAX_BADGE = 9999;/);
	assert.match(badge, /FILES_TAG_PREFIXES = \{"file\.", "air\."\};/);
	assert.match(read('src/push.ts'), /export const MAX_BADGE = 9999;/);
	// The Mail feature is removed. No shell file reads the mail API or uses the mail channel.
	for (const f of ['src/push.ts', 'src/shell.ts', `${IOS}/ScoutShellPlugin.swift`, 'android/app/src/main/res/values/strings.xml']) {
		assert.doesNotMatch(read(f), /api\/mail|scout_mail|mailThreadPrefix|unread Inbox/, f);
	}
	// The iPhone shows the alert, the badge and the sound also while the app is open.
	assert.match(read('capacitor.config.ts'), /presentationOptions: \['badge', 'sound', 'alert'\]/);
});
