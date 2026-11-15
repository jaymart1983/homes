// Set the iPhone build number (CURRENT_PROJECT_VERSION) to the date of today in the form YYYYMMDDNN.
// The shell reads the date from the build number for the TestFlight reminder (src/reminder.ts).
// NN starts at 01. A second build on the same day gets 02, and so on.
// Use: node scripts/ios-build-number.mjs [--date YYYY-MM-DD] [--check]
//   --check  print the current build number and its age, change nothing.
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

export const PBXPROJ = join(dirname(fileURLToPath(import.meta.url)), '..', 'ios/App/App.xcodeproj/project.pbxproj');
const SETTING = /CURRENT_PROJECT_VERSION = (\d+);/g;

/** Return the next build number for the day. today is YYYY-MM-DD. */
export function nextBuildNumber(current, today) {
	if (!/^\d{4}-\d{2}-\d{2}$/.test(today)) throw new Error(`The date "${today}" is not in the form YYYY-MM-DD.`);
	const day = today.replaceAll('-', '');
	const cur = String(current);
	if (/^\d{10}$/.test(cur) && cur.slice(0, 8) === day) {
		const n = Number(cur.slice(8)) + 1;
		if (n > 99) throw new Error('The project has 99 builds for this day. Use the next day.');
		return `${day}${String(n).padStart(2, '0')}`;
	}
	if (/^\d{10}$/.test(cur) && cur.slice(0, 8) > day) {
		throw new Error(`The current build number ${cur} is later than ${today}. A build number must increase.`);
	}
	return `${day}01`;
}

/** Return the build numbers in the project file. */
export function readBuildNumbers(text) {
	return [...text.matchAll(SETTING)].map((m) => m[1]);
}

export function setBuildNumber(text, value) {
	return text.replace(SETTING, `CURRENT_PROJECT_VERSION = ${value};`);
}

function main(argv) {
	const dateArg = argv.indexOf('--date');
	const today = dateArg >= 0 ? argv[dateArg + 1] : new Date().toISOString().slice(0, 10);
	const text = readFileSync(PBXPROJ, 'utf8');
	const numbers = [...new Set(readBuildNumbers(text))];
	if (numbers.length !== 1) throw new Error(`The project file must have one build number. It has: ${numbers.join(', ')}.`);
	const current = numbers[0];
	if (argv.includes('--check')) {
		console.log(`[mobile] The iPhone build number is ${current}.`);
		return;
	}
	const next = nextBuildNumber(current, today);
	writeFileSync(PBXPROJ, setBuildNumber(text, next));
	console.log(`[mobile] The iPhone build number changed from ${current} to ${next}.`);
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
	main(process.argv.slice(2));
}
