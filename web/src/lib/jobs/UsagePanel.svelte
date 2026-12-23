<!--
	Usage panel of one provider (work package L12, subsystem-listings.md section 11, row L12).
	It shows credits today, credits this month, the forecast for the month end (floodInfo included for
	realtyapi-redfin, PLAN.md section 5), the cost in USD, the vendor balance and the key presence (last 4
	characters only). The enable switch calls POST /api/jobs/providers/{key}/enabled (admin only).
	The panel shows text only. It makes no link and no image from a value.
-->
<script lang="ts">
	import { api, errorText } from '../api';
	import {
		billingText,
		capText,
		credits,
		eventText,
		keyText,
		money,
		stateText,
		when,
		type ProviderUsage
	} from './types';

	interface Props {
		provider: ProviderUsage;
		globalPause: boolean;
		canSwitch: boolean;
		onchange: (p: ProviderUsage) => void;
	}

	let { provider: p, globalPause, canSwitch, onchange }: Props = $props();

	let busy = $state(false);
	let error = $state('');

	const switchId = $derived(`switch-${p.key}`);
	const blocked = $derived(!p.enabled && p.enable_refusal !== null);

	async function toggle(e: Event) {
		const box = e.currentTarget as HTMLInputElement;
		const want = box.checked;
		// The server decides. The box shows the server state after the answer.
		box.checked = p.enabled;
		busy = true;
		error = '';
		try {
			const res = await api<{ provider: ProviderUsage }>(`/api/jobs/providers/${encodeURIComponent(p.key)}/enabled`, {
				method: 'POST',
				body: { enabled: want }
			});
			onchange(res.provider);
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}
</script>

<section class="card provider" aria-labelledby={`h-${p.key}`} data-testid={`provider-${p.key}`}>
	<header>
		<div>
			<h2 id={`h-${p.key}`}>{p.name}</h2>
			<div class="muted small mono">{p.key}</div>
		</div>
		<div class="switch">
			<input
				id={switchId}
				type="checkbox"
				role="switch"
				checked={p.enabled}
				disabled={!canSwitch || busy || blocked}
				aria-describedby={`state-${p.key}`}
				onchange={toggle}
				data-testid="enable-switch"
			/>
			<label for={switchId}>Enabled</label>
		</div>
	</header>
	<p id={`state-${p.key}`} class="small" data-testid="provider-state">{stateText(p, globalPause)}</p>
	{#if p.pause_reason && !p.enabled}
		<p class="muted small">Reason: {p.pause_reason}</p>
	{/if}
	{#if blocked}
		<p class="note small" data-testid="enable-refusal">{p.enable_refusal}</p>
	{/if}
	{#if !canSwitch}
		<p class="muted small">Only the admin can turn a provider on or off.</p>
	{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}

	{#if p.key_file}
		<p class={p.key_file.present ? 'small' : 'note small'} data-testid="key-presence">{keyText(p.key_file)}</p>
	{/if}

	{#if p.paid}
		<dl class="grid" data-testid="usage">
			<div>
				<dt>Credits today</dt>
				<dd data-testid="credits-today">{credits(p.usage.credits_today)}</dd>
				<dd class="muted small">{p.usage.requests_today} requests, {p.usage.refused_today} refused</dd>
			</div>
			<div>
				<dt>Credits this month</dt>
				<dd data-testid="credits-month">{credits(p.usage.credits_month)}</dd>
				<dd class="muted small">Cap: {capText(p)}</dd>
			</div>
			<div>
				<dt>Forecast for the month end</dt>
				<dd data-testid="forecast">{credits(p.forecast.credits)}</dd>
				{#if p.forecast.flood_info_included}
					<dd class="muted small" data-testid="forecast-flood">
						Listings {credits(p.forecast.listing_credits)} plus floodInfo {credits(p.forecast.flood_info_credits)}
						({p.forecast.flood_info_used} used, cap {p.forecast.flood_info_cap})
					</dd>
				{/if}
			</div>
			<div>
				<dt>Cost in USD</dt>
				<dd data-testid="cost">{money(p.usage.spend_month_usd)} this month</dd>
				<dd class="muted small" data-testid="cost-forecast">{money(p.forecast.spend_usd)} at the month end (forecast)</dd>
			</div>
			<div>
				<dt>Vendor balance</dt>
				<dd data-testid="balance">{credits(p.balance.credits)}</dd>
				<dd class="muted small">
					Reported {when(p.balance.at)}{#if p.balance.runway_days !== null}. Covers about {p.balance.runway_days} days{/if}
				</dd>
			</div>
			<div>
				<dt>Billing</dt>
				<dd>{billingText(p)}</dd>
				<dd class="muted small">Phase: {p.billing.budget_phase.replace('_', ' ')}</dd>
			</div>
		</dl>

		{#if p.forecast.over_cap}
			<p class="note small" data-testid="over-cap">
				The forecast is more than the monthly credit cap. The budget stops each request at the cap.
			</p>
		{/if}
		{#if p.balance.purchase_need !== null && p.balance.purchase_need > 0}
			<p class="note small" data-testid="purchase-need">
				The balance does not cover the forecast. Buy about {credits(p.balance.purchase_need)} before the month end.
			</p>
		{/if}
		{#if p.forecast.plan_low !== null && p.forecast.plan_high !== null}
			<p class="muted small">
				Plan estimate for the steady state: {credits(p.forecast.plan_low)} to {credits(p.forecast.plan_high)} each month,
				floodInfo included (estimate).
			</p>
		{/if}
		{#if p.usage.settings_error}
			<p class="error small">{p.usage.settings_error}</p>
		{/if}
	{:else}
		<p class="muted small" data-testid="usage-free">
			{p.usage.requests_today} requests today, {p.usage.requests_month} this month.
		</p>
	{/if}

	{#if p.events.length}
		<details>
			<summary class="small">Last stops and pauses ({p.events.length})</summary>
			<ul class="events small">
				{#each p.events as e, i (i)}
					<li>{eventText(e)}</li>
				{/each}
			</ul>
		</details>
	{/if}
</section>

<style>
	header {
		display: flex;
		justify-content: space-between;
		align-items: flex-start;
		gap: 12px;
	}
	h2 {
		margin: 0;
		font-size: 1.1rem;
	}
	.switch {
		display: flex;
		align-items: center;
		gap: 8px;
		min-height: var(--touch);
	}
	.switch input {
		width: 24px;
		height: 24px;
		margin: 0;
		accent-color: var(--accent);
	}
	.switch label {
		margin: 0;
	}
	.grid {
		display: grid;
		grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
		gap: 12px;
		margin: 12px 0;
	}
	.grid div {
		background: var(--surface-2);
		border-radius: var(--radius);
		padding: 8px 12px;
		min-width: 0;
	}
	dt {
		font-size: 0.85rem;
		color: var(--text-2);
	}
	dd {
		margin: 2px 0 0;
		overflow-wrap: anywhere;
	}
	.small {
		font-size: 0.875rem;
	}
	.events {
		padding-left: 18px;
		margin: 6px 0 0;
	}
</style>
