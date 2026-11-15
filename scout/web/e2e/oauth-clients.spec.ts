// OAUTH-UI browser checks: Admin > Settings > "OAuth Clients" and "AI Service" (admin only).
// Add a client (name only), see the client ID and the secret one time, reset the secret, rename, revoke, delete.
// The tests answer each /api/ai/ request. The page must fit a phone that is 375 px wide.
import { expect, test, type BrowserContext, type Route } from '@playwright/test';
import { guardNetwork, mockApi, noHorizontalScroll, USER } from './helpers';

interface Row {
	id: number;
	client_id: string;
	client_kind: string;
	kind_label: string;
	client_name: string;
	redirect_uris: string[];
	rotate_refresh: boolean;
	registration: string;
	confidential: boolean;
	created_at: string;
	disabled_at: string | null;
	last_used_at: string | null;
	users: { user: string; tokens: number }[];
}

const CLAUDE: Row = {
	id: 1,
	client_id: 'https://claude.ai/oauth/mcp-oauth-client-metadata',
	client_kind: 'claude',
	kind_label: 'Claude',
	client_name: 'Claude',
	redirect_uris: ['https://claude.ai/api/mcp/auth_callback'],
	rotate_refresh: true,
	registration: 'cimd',
	confidential: false,
	created_at: '2026-11-10T10:00:00Z',
	disabled_at: null,
	last_used_at: '2026-11-14T10:00:00Z',
	users: [{ user: 'Owner', tokens: 2 }]
};

/** Answer the /api/ai/ routes from a small list in memory. Return the list and the requests. */
async function mockClients(ctx: BrowserContext) {
	const state = {
		rows: [CLAUDE] as Row[],
		key: { set: false, last4: null as string | null, updated_at: null as string | null },
		calls: [] as { method: string; path: string; body: unknown; csrf: string | null }[],
		next: 2
	};
	await ctx.route(/\/api\/ai\//, async (route: Route) => {
		const req = route.request();
		const path = new URL(req.url()).pathname;
		const method = req.method();
		const json = (status: number, body: unknown) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
		if (method !== 'GET') state.calls.push({ method, path, body: req.postDataJSON(), csrf: req.headers()['x-csrf-token'] ?? null });
		if (path === '/api/ai/registration') return json(200, { on: false, open_until: null, minutes: 15, pending: [] });
		if (path === '/api/ai/service') return json(200, { claude_key: state.key });
		if (path === '/api/ai/service/claude-key' && method === 'PUT') {
			const key = (req.postDataJSON() as { key: string }).key;
			if (key.length < 20) return json(422, { detail: 'The key must have 20 to 300 characters.' });
			state.key = { set: true, last4: key.slice(-4), updated_at: '2026-11-15T10:00:00Z' };
			return json(200, { claude_key: state.key });
		}
		if (path === '/api/ai/service/claude-key' && method === 'DELETE') {
			state.key = { set: false, last4: null, updated_at: null };
			return json(200, { claude_key: state.key });
		}
		if (path === '/api/ai/clients' && method === 'GET') return json(200, { clients: state.rows, register_window: null });
		if (path === '/api/ai/clients' && method === 'POST') {
			const body = req.postDataJSON() as { name: string };
			if (!body.name.trim()) return json(422, { detail: 'The name must have one visible character or more.' });
			const id = state.next++;
			state.rows.push({
				...CLAUDE,
				id,
				client_id: `scout-client-00000${id}`,
				client_kind: 'mcp_other',
				kind_label: 'Other MCP client',
				client_name: body.name,
				redirect_uris: [],
				registration: 'manual',
				confidential: true,
				last_used_at: null,
				users: []
			});
			return json(200, { id, client_id: state.rows[state.rows.length - 1].client_id, client_secret: `sgcs_first_${id}` });
		}
		const m = /^\/api\/ai\/clients\/(\d+)(\/secret|\/revoke|\/disable|\/enable)?$/.exec(path);
		const row = m ? state.rows.find((r) => r.id === Number(m[1])) : undefined;
		if (m && !row) return json(404, { detail: 'No client has this ID.' });
		if (row && m![2] === '/secret') return json(200, { id: row.id, client_id: row.client_id, client_secret: `sgcs_second_${row.id}`, revoked_tokens: 2 });
		if (row && m![2] === '/revoke') {
			row.users = [];
			return json(200, { status: 'revoked', removed_tokens: 2 });
		}
		if (row && m![2] === '/disable') {
			row.disabled_at = '2026-11-15T10:00:00Z';
			row.users = [];
			return json(200, { status: 'disabled' });
		}
		if (row && m![2] === '/enable') {
			row.disabled_at = null;
			return json(200, { status: 'enabled' });
		}
		if (row && !m![2] && method === 'PATCH') {
			row.client_name = (req.postDataJSON() as { name: string }).name;
			return json(200, { status: 'renamed', client_name: row.client_name });
		}
		if (row && !m![2] && method === 'DELETE') {
			state.rows = state.rows.filter((r) => r.id !== row.id);
			return json(200, { status: 'deleted', removed_tokens: 2 });
		}
		return json(404, { detail: 'No mock for this path.' });
	});
	return state;
}

test('the admin adds a client, resets its secret, renames it and deletes it on a 375 px phone', async ({ page, context, baseURL }) => {
	await page.setViewportSize({ width: 375, height: 800 });
	await mockApi(context);
	const state = await mockClients(context);
	await guardNetwork(context, baseURL!, 'mock');

	// The section is on the Settings tab of the Admin page, next to "Client registration".
	await page.goto('/admin/profile');
	await expect(page.getByTestId('oauth-clients')).toHaveCount(0);
	await expect(page.getByTestId('connected-apps')).toHaveCount(0);
	await page.getByRole('navigation', { name: 'Admin' }).getByRole('link', { name: 'Settings' }).click();
	const section = page.getByTestId('oauth-clients');
	await expect(section.getByRole('heading', { name: 'OAuth Clients' })).toBeVisible();
	await expect(page.getByTestId('client-registration')).toBeVisible();
	await expect(page.getByTestId('connected-apps')).toHaveCount(0);
	// The MCP address with a copy button is in the header area.
	await expect(section.getByRole('button', { name: 'Copy the MCP address' })).toBeVisible();
	await expect(section).toContainText('/mcp');

	// Claude (published identity): status, last use, the badge "No secret". Its menu has two items.
	const claude = section.getByTestId('oauth-client').filter({ hasText: CLAUDE.client_id });
	await expect(claude.getByText('Claude', { exact: true })).toBeVisible();
	await expect(claude.getByTestId('client-status')).toHaveText('Connected');
	await expect(claude).toContainText('Last use Nov 14, 2026');
	await expect(claude.getByText('No secret', { exact: true })).toBeVisible();
	await expect(claude.getByRole('button', { name: 'Help' }).first()).toHaveAttribute('title', /Claude uses PKCE and needs no secret/);
	await claude.getByRole('button', { name: 'Actions for Claude' }).click();
	await expect(claude.getByRole('menuitem')).toHaveText(['Revoke access', 'Disable']);
	await page.keyboard.press('Escape');
	await expect(claude.getByRole('menu')).toHaveCount(0);

	// Add: a small dialog with a name only.
	await section.getByRole('button', { name: 'Add', exact: true }).click();
	const add = page.getByRole('dialog', { name: 'Add OAuth client' });
	await expect(add.getByRole('textbox')).toHaveCount(1);
	await add.getByLabel('Name').fill('Laptop tool');
	await add.getByRole('button', { name: 'Add' }).click();

	// The client ID and the secret show one time, with a copy button for each.
	const result = page.getByTestId('secret-result');
	await expect(result.locator('#sr-id')).toHaveValue('scout-client-000002');
	await expect(result.locator('#sr-secret')).toHaveValue('sgcs_first_2');
	await expect(result).toContainText('Shown one time');
	await expect(result.getByRole('button', { name: 'Copy the client ID' })).toBeVisible();
	await result.getByRole('button', { name: 'Copy the client secret' }).click();
	await expect(result.getByRole('button', { name: 'Copy the client secret' })).toHaveAttribute('data-state', /done|failed/);
	expect(state.calls[0]).toMatchObject({ method: 'POST', path: '/api/ai/clients', body: { name: 'Laptop tool' } });
	expect(state.calls[0].csrf).not.toBeNull();
	await noHorizontalScroll(page);
	await result.getByRole('button', { name: 'Done' }).click();
	await expect(result).toHaveCount(0);
	await expect(page.locator('body')).not.toContainText('sgcs_');

	// The row shows the name, the status and the last use. The menu has each action.
	const row = section.getByTestId('oauth-client').filter({ hasText: 'scout-client-000002' });
	await expect(row.getByText('Laptop tool', { exact: true })).toBeVisible();
	await expect(row.getByTestId('client-status')).toHaveText('Not connected');
	await expect(row).toContainText('Last use never');
	await row.getByRole('button', { name: 'Actions for Laptop tool' }).click();
	await expect(row.getByRole('menuitem')).toHaveText(['Reset secret', 'Rename', 'Revoke access', 'Disable', 'Delete']);

	// Reset secret: a confirm dialog. Cancel changes nothing. Then the new secret shows one time.
	await row.getByRole('menuitem', { name: 'Reset secret' }).click();
	let confirm = page.getByRole('dialog', { name: 'Reset the secret of Laptop tool?' });
	await expect(confirm).toContainText('The old secret and the tokens stop now.');
	await confirm.getByRole('button', { name: 'Cancel' }).click();
	expect(state.calls).toHaveLength(1);
	await row.getByRole('button', { name: 'Actions for Laptop tool' }).click();
	await row.getByRole('menuitem', { name: 'Reset secret' }).click();
	await confirm.getByRole('button', { name: 'Reset secret' }).click();
	await expect(result.locator('#sr-secret')).toHaveValue('sgcs_second_2');
	expect(state.calls[1]).toMatchObject({ method: 'POST', path: '/api/ai/clients/2/secret' });
	await result.getByRole('button', { name: 'Done' }).click();

	// Rename.
	await row.getByRole('button', { name: 'Actions for Laptop tool' }).click();
	await row.getByRole('menuitem', { name: 'Rename' }).click();
	const rename = page.getByRole('dialog', { name: 'Rename client' });
	await expect(rename.getByLabel('Name')).toHaveValue('Laptop tool');
	await rename.getByLabel('Name').fill('Desk tool');
	await rename.getByRole('button', { name: 'Rename' }).click();
	await expect(row.getByText('Desk tool', { exact: true })).toBeVisible();
	expect(state.calls[2]).toMatchObject({ method: 'PATCH', path: '/api/ai/clients/2', body: { name: 'Desk tool' } });

	// Delete: a confirm dialog, then the client leaves the list.
	await row.getByRole('button', { name: 'Actions for Desk tool' }).click();
	await row.getByRole('menuitem', { name: 'Delete' }).click();
	confirm = page.getByRole('dialog', { name: 'Delete Desk tool?' });
	await expect(confirm).toContainText('stop now');
	await confirm.getByRole('button', { name: 'Delete' }).click();
	await expect(row).toHaveCount(0);
	expect(state.calls[3]).toMatchObject({ method: 'DELETE', path: '/api/ai/clients/2' });
	expect(state.calls[3].csrf).not.toBeNull();
	await noHorizontalScroll(page);
});

test('revoke access, disable and enable a client with a confirm dialog', async ({ page, context, baseURL }) => {
	await mockApi(context);
	const state = await mockClients(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/settings');
	const claude = page.getByTestId('oauth-client').filter({ hasText: CLAUDE.client_id });
	await expect(claude.getByTestId('client-status')).toHaveText('Connected');
	await claude.getByRole('button', { name: 'Actions for Claude' }).click();
	await claude.getByRole('menuitem', { name: 'Revoke access' }).click();
	const confirm = page.getByRole('dialog', { name: 'Revoke access of Claude?' });
	await confirm.getByRole('button', { name: 'Revoke access' }).click();
	await expect(claude.getByTestId('client-status')).toHaveText('Not connected');
	expect(state.calls[0]).toMatchObject({ method: 'POST', path: '/api/ai/clients/1/revoke' });
	expect(state.calls[0].csrf).not.toBeNull();

	await claude.getByRole('button', { name: 'Actions for Claude' }).click();
	await claude.getByRole('menuitem', { name: 'Disable' }).click();
	await page.getByRole('dialog', { name: 'Disable Claude?' }).getByRole('button', { name: 'Disable' }).click();
	await expect(claude.getByTestId('client-status')).toHaveText('Disabled');
	await claude.getByRole('button', { name: 'Actions for Claude' }).click();
	await expect(claude.getByRole('menuitem')).toHaveText(['Revoke access', 'Enable']);
	await claude.getByRole('menuitem', { name: 'Enable' }).click();
	await expect(claude.getByTestId('client-status')).toHaveText('Not connected');
	expect(state.calls.map((c) => c.path)).toEqual(['/api/ai/clients/1/revoke', '/api/ai/clients/1/disable', '/api/ai/clients/1/enable']);
});

test('AI Service: set, replace and remove the Claude API key', async ({ page, context, baseURL }) => {
	await page.setViewportSize({ width: 375, height: 800 });
	await mockApi(context);
	const state = await mockClients(context);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/settings');
	const section = page.getByTestId('ai-service');
	await expect(section.getByRole('heading', { name: 'AI Service' })).toBeVisible();
	await expect(section.getByTestId('claude-key-value')).toHaveText('Not set');
	await expect(section.getByRole('button', { name: 'Remove' })).toHaveCount(0);

	await section.getByRole('button', { name: 'Add', exact: true }).click();
	const dialog = page.getByRole('dialog', { name: 'Claude API key' });
	await expect(dialog.getByLabel('New key')).toHaveAttribute('type', 'password');
	await dialog.getByLabel('New key').fill('short');
	await dialog.getByRole('button', { name: 'Save' }).click();
	await expect(dialog.getByRole('alert')).toContainText('20 to 300');
	await dialog.getByLabel('New key').fill('sk-ant-test-0000000000000000abcd');
	await dialog.getByRole('button', { name: 'Save' }).click();
	await expect(dialog).toHaveCount(0);
	await expect(section.getByTestId('claude-key-value')).toHaveText('Set ••••abcd');
	expect(state.calls[1]).toMatchObject({ method: 'PUT', path: '/api/ai/service/claude-key' });
	expect(state.calls[1].csrf).not.toBeNull();
	await expect(page.locator('body')).not.toContainText('sk-ant-test');
	await noHorizontalScroll(page);

	await section.getByRole('button', { name: 'Replace' }).click();
	await dialog.getByLabel('New key').fill('sk-ant-test-0000000000000000wxyz');
	await dialog.getByRole('button', { name: 'Save' }).click();
	await expect(section.getByTestId('claude-key-value')).toHaveText('Set ••••wxyz');

	await section.getByRole('button', { name: 'Remove' }).click();
	await page.getByRole('dialog', { name: 'Remove the Claude API key?' }).getByRole('button', { name: 'Remove' }).click();
	await expect(section.getByTestId('claude-key-value')).toHaveText('Not set');
	expect(state.calls.at(-1)).toMatchObject({ method: 'DELETE', path: '/api/ai/service/claude-key' });
});

test('a member sees no OAuth clients and no AI service section', async ({ page, context, baseURL }) => {
	await mockApi(context);
	await mockClients(context);
	await context.route('**/api/auth/me', (route) =>
		route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...USER, role: 'member' }) })
	);
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/settings');
	await expect(page.getByRole('heading', { name: 'Sessions' })).toBeVisible();
	await expect(page.getByTestId('oauth-clients')).toHaveCount(0);
	await expect(page.getByTestId('ai-service')).toHaveCount(0);
	await page.goto('/admin/profile');
	await expect(page.getByRole('heading', { name: 'Password' })).toBeVisible();
	await expect(page.getByTestId('oauth-clients')).toHaveCount(0);
});

test('client registration: the switch, the pending list, Approve and Deny (admin only)', async ({ page, context, baseURL }) => {
	await page.setViewportSize({ width: 375, height: 800 });
	await mockApi(context);
	const pending = {
		id: 9,
		client_id: 'scout-dcr-mcp-other-000009',
		client_kind: 'mcp_other',
		kind_label: 'Other MCP client',
		client_name: 'Inspector',
		redirect_uris: ['https://inspector.example.test/oauth/callback'],
		registered_at: '2026-11-15T10:00:00Z',
		registered_ip: '203.0.113.9'
	};
	const reg = { on: false, open_until: null as string | null, minutes: 15, pending: [] as (typeof pending)[] };
	const calls: { path: string; body: unknown; csrf: string | null }[] = [];
	await context.route(/\/api\/ai\/registration/, (route) => {
		const req = route.request();
		const path = new URL(req.url()).pathname;
		if (req.method() === 'POST') {
			calls.push({ path, body: req.postDataJSON(), csrf: req.headers()['x-csrf-token'] ?? null });
			if (path === '/api/ai/registration') {
				reg.on = (req.postDataJSON() as { on: boolean }).on;
				reg.open_until = reg.on ? '2099-01-01T00:15:00Z' : null;
			} else {
				reg.on = false;
				reg.open_until = null;
				reg.pending = [];
			}
		}
		return route.fulfill({ contentType: 'application/json', body: JSON.stringify(reg) });
	});
	await guardNetwork(context, baseURL!, 'mock');
	await page.goto('/admin/settings');
	const section = page.getByTestId('client-registration');
	const toggle = section.getByRole('switch', { name: 'Client registration' });
	// Off by default. The tooltip explains the switch and the 15 minute timeout.
	await expect(toggle).not.toBeChecked();
	await expect(section).toContainText('Off');
	await expect(section.locator('label.switch')).toHaveAttribute('title', /turns off by itself after 15 minutes/);
	await expect(section.getByText('Pending')).toHaveCount(0);

	await toggle.check();
	await expect(section).toContainText('On until');
	expect(calls[0]).toMatchObject({ path: '/api/ai/registration', body: { on: true } });
	expect(calls[0].csrf).not.toBeNull();

	// An app registers. The pending client shows with its name and its redirect URI.
	reg.pending = [pending];
	reg.on = false;
	reg.open_until = null;
	await page.reload();
	const row = section.getByTestId('pending-client');
	await expect(section.getByRole('heading', { name: 'Pending' })).toBeVisible();
	await expect(row).toContainText('Inspector');
	await expect(row).toContainText('https://inspector.example.test/oauth/callback');
	await noHorizontalScroll(page);
	await row.getByRole('button', { name: 'Approve' }).click();
	await expect(row).toHaveCount(0);
	await expect(toggle).not.toBeChecked();
	expect(calls[1]).toMatchObject({ path: '/api/ai/registration/9/approve' });

	reg.pending = [pending];
	await page.reload();
	await row.getByRole('button', { name: 'Deny' }).click();
	await expect(row).toHaveCount(0);
	expect(calls[2]).toMatchObject({ path: '/api/ai/registration/9/deny' });
	expect(calls[2].csrf).not.toBeNull();

	// A member has no client registration section.
	await context.route('**/api/auth/me', (route) =>
		route.fulfill({ contentType: 'application/json', body: JSON.stringify({ ...USER, role: 'member' }) })
	);
	await page.reload();
	await expect(page.getByRole('heading', { name: 'Sessions' })).toBeVisible();
	await expect(section).toHaveCount(0);
});
