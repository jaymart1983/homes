<!--
	Settings > Car app (AA-01, PLAN.md section 10 item 5).
	A tap makes one car code (a near:read device token). The page shows it one time as a QR code.
	The QR code is an inline SVG made in the browser. No request leaves the app.
-->
<script lang="ts">
	import { onMount } from 'svelte';
	import { encode } from 'uqr';
	import { api, errorText } from '../api';
	import { date } from '../format';
	import { phoneLink, qrPath, type CarToken, type NewCarToken } from './car';

	let tokens = $state<CarToken[]>([]);
	let max = $state(5);
	let made = $state<NewCarToken | null>(null);
	let busy = $state(false);
	let copied = $state(false);
	let error = $state('');
	// The phone link works only in the Scout Android app and in an Android browser.
	const android = typeof navigator !== 'undefined' && /Android/i.test(navigator.userAgent);

	let qr = $derived.by(() => {
		if (!made) return null;
		const { size, data } = encode(made.qr_url, { ecc: 'M', border: 0 });
		return qrPath(size, data);
	});
	let phoneUrl = $derived(made ? phoneLink(made.token) : null);

	async function load() {
		try {
			const r = await api<{ tokens: CarToken[]; max: number }>('/api/auth/device-tokens');
			tokens = r.tokens;
			max = r.max;
		} catch (err) {
			error = errorText(err);
		}
	}

	onMount(load);

	async function create() {
		busy = true;
		error = '';
		copied = false;
		try {
			made = await api<NewCarToken>('/api/auth/device-tokens', { method: 'POST', body: { label: 'Car' } });
			await load();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function remove(t: CarToken) {
		error = '';
		try {
			await api(`/api/auth/device-tokens/${t.id}/revoke`, { method: 'POST' });
			if (made?.id === t.id) made = null;
			await load();
		} catch (err) {
			error = errorText(err);
		}
	}

	async function copy() {
		if (!made) return;
		try {
			await navigator.clipboard.writeText(made.token);
			copied = true;
		} catch {
			error = 'The browser did not copy the code.';
		}
	}
</script>

<section class="card" aria-labelledby="car-h">
	<h2 id="car-h">
		Car app
		<span class="info" title="Android Auto shows listings near the car. Make a code here. Then scan it with the Android phone, or open the link on that phone. The code can read nearby rows only.">ⓘ</span>
	</h2>
	{#if made && qr}
		<svg class="qr" viewBox="0 0 {qr.box} {qr.box}" role="img" aria-label="QR code for the car app" shape-rendering="crispEdges">
			<rect width={qr.box} height={qr.box} fill="#fff" />
			<path d={qr.d} fill="#000" />
		</svg>
		<p class="row">
			{#if android && phoneUrl}
				<a href={phoneUrl} rel="external noopener noreferrer" data-testid="car-phone-link">Connect this phone</a>
			{/if}
			<button onclick={copy}>{copied ? 'Copied' : 'Copy code'}</button>
			<button onclick={() => (made = null)} title="The code is not shown again.">Done</button>
		</p>
	{:else}
		<button class="primary" onclick={create} disabled={busy || tokens.length >= max} data-testid="car-new-code">New car code</button>
	{/if}
	<ul class="tokens">
		{#each tokens as t (t.id)}
			<li>
				<div>
					<strong>{t.label}</strong>
					<div class="muted small">Made {date(t.created_at)}. {t.last_used_at ? `Last use ${date(t.last_used_at)}.` : 'Not used.'}</div>
				</div>
				<button onclick={() => remove(t)}>Remove</button>
			</li>
		{/each}
	</ul>
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

<style>
	.qr {
		display: block;
		width: min(240px, 100%);
		height: auto;
		margin: 8px 0 12px;
	}
	.row {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		align-items: center;
	}
	.info {
		cursor: help;
		font-weight: normal;
	}
	.tokens {
		list-style: none;
		padding: 0;
		margin: 8px 0;
	}
	.tokens li {
		display: flex;
		justify-content: space-between;
		align-items: center;
		gap: 12px;
		padding: 8px 0;
		border-bottom: 1px solid var(--border);
	}
	.tokens button {
		flex: none;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
