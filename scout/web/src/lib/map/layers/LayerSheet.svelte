<!--
	Layer sheet: the layer chips by group and the date filter of the event layer (PLAN.md section 9.3, UI-02).
	A chip is a toggle button (aria-pressed). Each touch target is 44 pixels or more.
-->
<script lang="ts">
	import { checkCustom, PRESETS, presetWindow, dayIn, windowLabel, type EventWindow, type WindowPreset } from '../../place/dates';
	import type { LayerGroup } from './groups';

	interface Props {
		groups: LayerGroup[];
		window: EventWindow;
		hideClosed: boolean;
		eventsNote: string;
		ontoggle: (key: string) => void;
		onwindow: (w: EventWindow) => void;
		onhideclosed: (v: boolean) => void;
		onclose: () => void;
	}
	let { groups, window: win, hideClosed, eventsNote, ontoggle, onwindow, onhideclosed, onclose }: Props = $props();

	const num = new Intl.NumberFormat('en-US');

	function pick(p: WindowPreset) {
		onwindow(p === 'custom' ? checkCustom(win.from, win.to) : presetWindow(p, dayIn(new Date())));
	}

	function setDay(which: 'from' | 'to', v: string) {
		onwindow(checkCustom(which === 'from' ? v : win.from, which === 'to' ? v : win.to));
	}
</script>

<section class="sheet" aria-label="Map layers" data-testid="layer-sheet">
	<header>
		<h2>Layers</h2>
		<button class="close" onclick={onclose} aria-label="Close the layer list">×</button>
	</header>
	{#each groups as g (g.key)}
		<div class="group" data-group={g.key}>
			<h3>{g.label}</h3>
			{#if g.chips.length}
				<div class="chips" role="group" aria-label={g.label}>
					{#each g.chips as c (c.key)}
						<button
							class="chip"
							class:on={c.on}
							aria-pressed={c.on}
							disabled={c.disabled}
							data-layer={c.key}
							onclick={() => ontoggle(c.key)}
						>
							{#if c.color}<span class="dot" style:background={c.color}></span>{/if}
							{c.label}{c.count !== null ? ` (${num.format(c.count)})` : ''}
						</button>
					{/each}
				</div>
			{/if}
			{#if g.note}<p class="muted small" title={g.hint}>{g.note}</p>{/if}
			{#if g.key === 'daily_life' && g.chips.length}
				<label class="switch">
					<input type="checkbox" checked={hideClosed} onchange={(e) => onhideclosed(e.currentTarget.checked)} />
					Hide closed places
				</label>
			{/if}
			{#if g.key === 'events'}
				<div class="when" role="group" aria-label="Event dates">
					{#each PRESETS as p (p.key)}
						<button class="chip small" class:on={win.preset === p.key} aria-pressed={win.preset === p.key} onclick={() => pick(p.key)}>
							{p.label}
						</button>
					{/each}
				</div>
				{#if win.preset === 'custom'}
					<div class="days">
						<label>From <input type="date" value={win.from} onchange={(e) => setDay('from', e.currentTarget.value)} /></label>
						<label>To <input type="date" value={win.to} min={win.from} onchange={(e) => setDay('to', e.currentTarget.value)} /></label>
					</div>
				{/if}
				<p class="muted small" data-testid="event-window">Dates: {windowLabel(win)}{eventsNote ? `. ${eventsNote}` : ''}</p>
			{/if}
		</div>
	{/each}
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
		justify-content: space-between;
	}
	h2 {
		margin: 0;
		font-size: 1.1rem;
	}
	h3 {
		margin: 12px 0 6px;
		font-size: 0.9rem;
		color: var(--text-2);
		text-transform: uppercase;
		letter-spacing: 0.04em;
	}
	.close {
		width: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.6rem;
	}
	.chips,
	.when {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
	}
	.chip {
		border-radius: 999px;
		padding: 0 12px;
		font-size: 0.9rem;
		display: inline-flex;
		align-items: center;
		gap: 6px;
		max-width: 100%;
	}
	.chip.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.chip:disabled {
		opacity: 0.5;
	}
	.chip.small {
		font-size: 0.85rem;
	}
	.dot {
		width: 10px;
		height: 10px;
		border-radius: 50%;
		flex: none;
	}
	.when {
		margin-top: 8px;
	}
	.days {
		display: flex;
		flex-wrap: wrap;
		gap: 8px;
		margin-top: 8px;
	}
	.days label {
		display: flex;
		align-items: center;
		gap: 6px;
	}
	.days input {
		min-height: var(--touch);
	}
	.switch {
		display: flex;
		align-items: center;
		gap: 8px;
		min-height: var(--touch);
		margin-top: 4px;
	}
	.switch input {
		width: 22px;
		height: 22px;
	}
	.small {
		font-size: 0.85rem;
		margin: 6px 0 0;
	}
</style>
