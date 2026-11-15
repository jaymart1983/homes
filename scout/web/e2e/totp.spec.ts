// TOTP enroll after the login step: the password field gets the login password one time only.
// A field that the user clears stays empty (lead test finding, fixed in UI-01).
import { expect, test } from '@playwright/test';
import { guardNetwork, mockApi } from './helpers';

test('the enroll password field fills one time and stays empty after the user clears it', async ({ page, context, baseURL }) => {
	await mockApi(context, { signedIn: false });
	await guardNetwork(context, baseURL!, 'mock');
	// Checked before mockApi: the login answers "enroll".
	await context.route('**/api/auth/login', (route) =>
		route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ next: 'enroll', csrf_token: 'c1' }) })
	);
	await page.goto('/');
	await page.getByLabel('User name').fill('owner');
	await page.getByLabel('Password').fill('test-password-1');
	await page.getByRole('button', { name: 'Log in' }).click();
	const field = page.locator('#enroll-password');
	await expect(field).toHaveValue('test-password-1');
	await field.fill('');
	await field.blur();
	await page.waitForTimeout(300);
	await expect(field).toHaveValue('');
	await field.fill('x');
	await field.press('Backspace');
	await page.waitForTimeout(300);
	await expect(field).toHaveValue('');
});
