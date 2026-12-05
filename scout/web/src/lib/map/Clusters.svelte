<!--
	Cluster controls (work package AI-11b, subsystem-area-intel.md section 7.6).
	Presets in this order: "Your rule", "Suggested", each saved rule. Then the values of the rule:
	categories, required rows ("Must include"), minimum count, distance, open status, chains, homes nearby and intent.
	"Save as rule" stores the values.
	Each change goes to the page at once. The page sends one query 300 ms after the last change.
	A person edits a rule here only. The MCP server has no rule write tool (PLAN.md section 13.5).
-->
<script lang="ts">
	import InfoTip from '../admin/InfoTip.svelte';
	import { errorText } from '../api';
	import { dismiss } from '../components/dismiss';
	import { createRule, deleteRule, storedPreset, updateRule, type Controls, type SavedRule } from '../cluster/api';
	import {
		addReq,
		distanceLabel,
		EPS_MAX,
		EPS_MIN,
		groupOn,
		INTENT_COLOR,
		INTENT_LABEL,
		MAX_REQUIRE_GROUPS,
		removeReq,
		reqOn,
		ruleGroups,
		sameParams,
		toggleGroup,
		toggleReq,
		type ClusterParams,
		type Intent
	} from '../cluster/rules';

	const REQUIRE_TIP = 'A cluster must have a place from each row. Example: a coffee shop and a bar.';

	export interface ClusterChoice {
		active: string;
		params: ClusterParams;
		intent: Intent;
		color: string | null;
	}

	interface Props {
		controls: Controls | null;
		on: boolean;
		choice: ClusterChoice;
		count: number;
		note: string;
		ontoggle: (on: boolean) => void;
		onchange: (c: ClusterChoice) => void;
		onrules: (rules: SavedRule[]) => void;
		onclose: () => void;
	}
	let { controls, on, choice, count, note, ontoggle, onchange, onrules, onclose }: Props = $props();

	let name = $state('');
	let busy = $state(false);
	let message = $state('');
	let error = $state('');

	let p = $derived(choice.params);
	let reqGroups = $derived(p.require_groups ?? []);
	let reqChoices = $derived(ruleGroups(p, controls?.groups ?? []));
	let color = $derived(choice.color ?? INTENT_COLOR[choice.intent]);
	let activeRule = $derived(controls?.rules.find((r) => `rule:${r.id}` === choice.active) ?? null);
	/** The seeded rules "Your rule" and "Suggested" show as the two preset buttons. */
	let ownRules = $derived(controls?.rules.filter((r) => !r.preset) ?? []);
	let blocks = $derived(
		[...new Set((controls?.areas ?? []).map((a) => a.block_m).filter((b): b is number => b !== null))].sort((a, b) => b - a).join(', ')
	);

	function setParams(next: ClusterParams) {
		// A changed value makes a custom rule, until the person saves it.
		const base = presetParams(choice.active);
		onchange({ ...choice, params: next, active: base && sameParams(base, next) ? choice.active : choice.active.startsWith('rule:') ? choice.active : 'custom' });
	}

	function presetParams(active: string): ClusterParams | null {
		if (!controls) return null;
		if (active.startsWith('preset:')) return storedPreset(controls, active.slice(7))?.params ?? null;
		return null;
	}

	function pickPreset(key: string) {
		const s = storedPreset(controls, key);
		if (s) onchange({ active: `preset:${key}`, params: { ...s.params }, intent: s.intent, color: s.color });
	}

	function pickRule(r: SavedRule) {
		onchange({ active: `rule:${r.id}`, params: { ...r.params }, intent: r.intent, color: r.color });
		name = r.name;
	}

	function num(e: Event): number {
		return Number((e.currentTarget as HTMLInputElement).value);
	}

	function setHomes(mode: string) {
		if (mode === 'off' || mode === 'count' || mode === 'density') setParams({ ...p, res_mode: mode, min_res_units: 1 });
	}

	function body(ruleName: string) {
		return { ...p, name: ruleName, intent: choice.intent, color };
	}

	async function run(work: () => Promise<void>) {
		busy = true;
		error = '';
		message = '';
		try {
			await work();
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	function save(e: SubmitEvent) {
		e.preventDefault();
		const wanted = name.trim();
		return run(async () => {
			// A save with the name of a stored rule changes that rule. This is also the way to change a preset.
			const same = controls?.rules.find((r) => r.name.toLowerCase() === wanted.toLowerCase());
			const row = same ? await updateRule(same.id, body(same.preset ? same.name : wanted)) : await createRule(body(wanted));
			onrules((controls?.rules ?? []).some((r) => r.id === row.id) ? (controls?.rules ?? []).map((r) => (r.id === row.id ? row : r)) : [...(controls?.rules ?? []), row]);
			const presetKey = row.preset ? controls?.presets.find((x) => x.name === row.name)?.key : undefined;
			onchange({ ...choice, active: presetKey ? `preset:${presetKey}` : `rule:${row.id}`, color: row.color });
			message = same ? 'Rule updated.' : 'Rule saved.';
		});
	}

	function remove(r: SavedRule) {
		return run(async () => {
			await deleteRule(r.id);
			onrules((controls?.rules ?? []).filter((x) => x.id !== r.id));
			onchange({ ...choice, active: 'custom' });
			name = '';
			message = 'Rule deleted.';
		});
	}
</script>

<section class="sheet" aria-label="Cluster controls" data-testid="cluster-sheet" use:dismiss={{ onclose, ignore: '[data-testid="pill-bar"]' }}>
	<header>
		<h2>Clusters</h2>
		<span class="muted small" data-testid="cluster-count">{on ? (note || `${count} shown`) : 'Off'}</span>
		<button class="hide" onclick={() => ontoggle(false)} data-testid="hide-layer">Hide layer</button>
		<button class="close" onclick={onclose} aria-label="Close">×</button>
	</header>

	<div class="row" role="group" aria-label="Presets" data-testid="cluster-presets">
		{#each controls?.presets ?? [] as preset (preset.key)}
			<button class="chip" class:on={choice.active === `preset:${preset.key}`} aria-pressed={choice.active === `preset:${preset.key}`} onclick={() => pickPreset(preset.key)}>
				{preset.name}
			</button>
		{/each}
		{#each ownRules as r (r.id)}
			<button class="chip" class:on={choice.active === `rule:${r.id}`} aria-pressed={choice.active === `rule:${r.id}`} onclick={() => pickRule(r)} title={r.stored?.stale === false ? '' : 'Listing cards use this rule after the next hourly update.'}>
				<span class="dot" style:background={r.color}></span>{r.name}
			</button>
		{/each}
	</div>

	<fieldset>
		<legend>Categories</legend>
		<div class="checks" data-testid="cluster-categories">
			{#each controls?.groups ?? [] as g (g.key)}
				<label class="check"><input type="checkbox" checked={groupOn(p, g)} onchange={() => setParams(toggleGroup(p, g))} />{g.label}</label>
			{/each}
		</div>
	</fieldset>

	<fieldset data-testid="cluster-require">
		<legend>Must include <InfoTip text={REQUIRE_TIP} /></legend>
		{#each reqGroups as grp, i (i)}
			<div class="row req" role="group" aria-label={`Must include ${i + 1}`}>
				{#each reqChoices as g (g.key)}
					<button type="button" class="chip small" class:on={reqOn(grp, g)} aria-pressed={reqOn(grp, g)} onclick={() => setParams(toggleReq(p, i, g))}>{g.label}</button>
				{/each}
				<button type="button" class="chip small" aria-label="Remove row" title="Remove row" onclick={() => setParams(removeReq(p, i))}>×</button>
			</div>
		{/each}
		{#if reqGroups.length < MAX_REQUIRE_GROUPS}
			<button type="button" class="chip small" onclick={() => setParams(addReq(p, controls?.groups ?? []))} data-testid="cluster-require-add">+ Row</button>
		{/if}
	</fieldset>

	<div class="grid2">
		<div>
			<label for="c-min" title="Places within the distance, the place itself included.">Minimum count</label>
			<input id="c-min" type="number" inputmode="numeric" min="2" max="10" step="1" value={p.min_count} onchange={(e) => setParams({ ...p, min_count: Math.min(10, Math.max(2, Math.round(num(e)) || 3)) })} />
		</div>
		<div>
			<label for="c-open">Open status</label>
			<select id="c-open" value={p.include_unknown ? 'unknown' : 'open'} onchange={(e) => setParams({ ...p, include_unknown: e.currentTarget.value === 'unknown' })}>
				<option value="open">Open only</option>
				<option value="unknown">Open and unknown</option>
			</select>
		</div>
	</div>

	<label for="c-eps" title="Straight-line distance between places of one cluster.">Distance: <strong data-testid="cluster-distance">{distanceLabel(p)}</strong></label>
	<input id="c-eps" type="range" min={EPS_MIN} max={EPS_MAX} step="10" value={p.eps_m ?? 150} oninput={(e) => setParams({ ...p, eps_m: num(e) })} data-testid="cluster-slider" />
	<button class="chip small" class:on={p.eps_m === null} aria-pressed={p.eps_m === null} onclick={() => setParams({ ...p, eps_m: null })} title={blocks ? `1 block is ${blocks} m, by area.` : ''} data-testid="cluster-block">
		1 block for this area
	</button>

	<label class="check"><input type="checkbox" checked={p.exclude_chains} onchange={(e) => setParams({ ...p, exclude_chains: e.currentTarget.checked })} />No chains</label>

	<div class="grid2">
		<div>
			<label for="c-homes" title="Homes within the homes distance of the cluster.">Homes nearby</label>
			<select id="c-homes" value={p.res_mode} onchange={(e) => setHomes(e.currentTarget.value)}>
				<option value="count">Any homes</option>
				<option value="density">Homes per acre</option>
				<option value="off">Off</option>
			</select>
		</div>
		{#if p.res_mode !== 'off'}
			<div>
				<label for="c-res-dist">Homes distance (m)</label>
				<input id="c-res-dist" type="number" inputmode="numeric" min="1" max="1000" step="10" placeholder="Same" title="Empty: the same as the cluster distance." value={p.res_dist_m ?? ''} onchange={(e) => setParams({ ...p, res_dist_m: e.currentTarget.value === '' ? null : Math.min(1000, Math.max(1, Math.round(num(e)) || 1)) })} />
			</div>
		{/if}
	</div>
	{#if p.res_mode === 'density'}
		<label for="c-density" title="Not calibrated. Test T-C1 sets the value.">Homes per acre: <strong>{p.min_units_acre}</strong></label>
		<input id="c-density" type="range" min="0" max="20" step="0.5" value={p.min_units_acre} oninput={(e) => setParams({ ...p, min_units_acre: num(e) })} />
	{/if}

	<div class="row" role="group" aria-label="Intent">
		{#each ['live_near', 'avoid'] as const as intent (intent)}
			<button class="chip" class:on={choice.intent === intent} aria-pressed={choice.intent === intent} onclick={() => onchange({ ...choice, intent, color: activeRule ? choice.color : null })}>
				<span class="dot" style:background={INTENT_COLOR[intent]}></span>{INTENT_LABEL[intent]}
			</button>
		{/each}
	</div>

	<form class="save" onsubmit={save}>
		<h3>Save as rule</h3>
		<div class="saverow">
			<input aria-label="Rule name" placeholder="Name" maxlength="80" bind:value={name} required data-testid="cluster-rule-name" />
			<input aria-label="Rule color" type="color" value={color} onchange={(e) => onchange({ ...choice, color: e.currentTarget.value.toUpperCase() })} />
			<button class="primary" disabled={busy || !name.trim()} data-testid="cluster-save">Save</button>
		</div>
		{#if activeRule && !activeRule.preset}
			<button type="button" disabled={busy} onclick={() => remove(activeRule)} data-testid="cluster-delete">Delete "{activeRule.name}"</button>
		{/if}
	</form>
	{#if message}<p class="muted small" role="status">{message}</p>{/if}
	{#if error}<p class="error" role="alert">{error}</p>{/if}
</section>

<style>
	.sheet {
		position: absolute;
		z-index: 16;
		left: 8px;
		right: 8px;
		bottom: 8px;
		max-height: 70%;
		overflow-y: auto;
		overscroll-behavior: contain;
		background: var(--surface);
		box-shadow: var(--shadow);
		border-radius: var(--radius);
		padding: 12px 14px 14px;
	}
	@media (min-width: 800px) {
		.sheet {
			left: 12px;
			right: auto;
			top: 112px;
			bottom: 12px;
			width: 360px;
			max-height: none;
		}
	}
	header {
		display: flex;
		align-items: center;
		gap: 8px;
	}
	header .muted {
		flex: 1;
	}
	h2 {
		margin: 0;
		font-size: 1.1rem;
	}
	h3 {
		font-size: 1rem;
		margin: 12px 0 4px;
	}
	.close {
		width: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.6rem;
	}
	.row,
	.checks {
		display: flex;
		flex-wrap: wrap;
		gap: 6px 10px;
		margin: 8px 0;
	}
	.chip {
		border-radius: 999px;
		padding: 0 14px;
		font-size: 0.9rem;
		display: inline-flex;
		align-items: center;
		gap: 6px;
	}
	.chip.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.req {
		margin: 4px 0;
		gap: 4px 6px;
	}
	.dot {
		width: 10px;
		height: 10px;
		border-radius: 50%;
		display: inline-block;
	}
	fieldset {
		border: none;
		padding: 0;
		margin: 8px 0 0;
	}
	legend {
		font-size: 0.9rem;
		color: var(--text-2);
	}
	.grid2 {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: 0 10px;
	}
	label.check {
		display: flex;
		align-items: center;
		gap: 6px;
		min-height: var(--touch);
		margin: 0;
		color: var(--text);
		font-size: 0.95rem;
	}
	.hide {
		color: var(--danger);
		font-size: 0.9rem;
		padding: 0 10px;
		flex: none;
	}
	label.check input {
		width: 20px;
		min-height: 20px;
		height: 20px;
		margin: 0;
	}
	input[type='range'] {
		width: 100%;
		padding: 0;
	}
	.save {
		border-top: 1px solid var(--border);
		margin-top: 12px;
	}
	.saverow {
		display: flex;
		gap: 6px;
		margin-bottom: 6px;
	}
	.saverow input:first-child {
		flex: 1;
		min-width: 0;
	}
	.saverow input[type='color'] {
		width: var(--touch);
		padding: 2px;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
