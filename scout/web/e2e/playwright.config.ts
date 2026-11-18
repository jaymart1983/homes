// Browser tests of the web shell and the map (P0-07). Run with e2e/run.sh. The phone project is 375 px wide (AIR-PLAN S2).
// The test server (e2e/server.py) uses the E-7 policy of the app. The tests answer each API request.
import { defineConfig, devices } from '@playwright/test';

const PORT = Number(process.env.SCOUT_E2E_PORT ?? 55471);

// MapLibre GL JS 6 needs WebGL2. Headless Chromium draws WebGL2 with SwiftShader.
const launchOptions = {
	args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist']
};

export default defineConfig({
	testDir: '.',
	outputDir: './test-results',
	timeout: 60_000,
	expect: { timeout: 15_000 },
	fullyParallel: false,
	workers: 2,
	retries: process.env.CI ? 1 : 0,
	reporter: [['list']],
	use: {
		baseURL: `http://127.0.0.1:${PORT}`,
		trace: 'retain-on-failure',
		serviceWorkers: 'block'
	},
	projects: [
		{ name: 'desktop', use: { ...devices['Desktop Chrome'], launchOptions } },
		{
			name: 'phone-375',
			use: {
				...devices['Desktop Chrome'],
				viewport: { width: 375, height: 812 },
				deviceScaleFactor: 3,
				isMobile: true,
				hasTouch: true,
				launchOptions
			}
		}
	],
	webServer: {
		command: `uv run --project .. --locked python e2e/server.py --port ${PORT}`,
		cwd: '..',
		url: `http://127.0.0.1:${PORT}/`,
		reuseExistingServer: false,
		timeout: 60_000
	}
});
