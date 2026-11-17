// Unit tests of the Backups card helpers (DB-BACKUP). The tests send no request.
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { resultText, sizeText, validSettings, validTime, whenText } from '../../src/lib/admin/backup.ts';

const LIMITS = {
	keep_daily: { min: 1, max: 60 },
	keep_weekly: { min: 0, max: 52 },
	keep_monthly: { min: 0, max: 36 }
};
const GOOD = { enabled: true, time: '03:30', keep_daily: 7, keep_weekly: 4, keep_monthly: 6 };

describe('backup card helpers', () => {
	it('shows a size in short units', () => {
		assert.equal(sizeText(null), '');
		assert.equal(sizeText(-1), '');
		assert.equal(sizeText(0), '0 B');
		assert.equal(sizeText(999), '999 B');
		assert.equal(sizeText(1500), '1.5 KB');
		assert.equal(sizeText(12_345_678), '12 MB');
		assert.equal(sizeText(2_500_000_000), '2.5 GB');
	});

	it('names each result', () => {
		assert.equal(resultText({ result: 'ok' }), 'OK');
		assert.equal(resultText({ result: 'error' }), 'Failed');
		assert.equal(resultText({ result: 'running' }), 'Running');
	});

	it('checks the time and the retention numbers as the server does', () => {
		assert.ok(validTime('00:00') && validTime('23:59') && validTime('03:30'));
		assert.ok(!validTime('3:30') && !validTime('24:00') && !validTime('12:60') && !validTime(''));
		assert.ok(validSettings(GOOD, LIMITS));
		assert.ok(!validSettings({ ...GOOD, time: '25:00' }, LIMITS));
		assert.ok(!validSettings({ ...GOOD, keep_daily: 0 }, LIMITS));
		assert.ok(!validSettings({ ...GOOD, keep_weekly: 53 }, LIMITS));
		assert.ok(!validSettings({ ...GOOD, keep_monthly: 1.5 }, LIMITS));
		assert.ok(validSettings({ ...GOOD, keep_weekly: 0, keep_monthly: 0 }, LIMITS));
	});

	it('shows a time in the time zone of the job', () => {
		assert.equal(whenText(null), '');
		// ICU can put a narrow no-break space before AM. The test reads each space as a plain space.
		assert.equal(whenText('2026-11-16T10:30:00+00:00', 'America/Denver').replace(/\s/g, ' '), 'Nov 16, 3:30 AM');
		assert.equal(whenText('not a date'), 'not a date');
	});
});
