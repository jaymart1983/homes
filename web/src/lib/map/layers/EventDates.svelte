<!--
	The date window of the event layer (UI-02). S5 moved it from the layer sheet into the Events pill popover.
-->
<script lang="ts">
	import { checkCustom, dayIn, PRESETS, presetWindow, windowLabel, type EventWindow, type WindowPreset } from '../../place/dates';

	interface Props {
		window: EventWindow;
		note: string;
		onwindow: (w: EventWindow) => void;
	}
	let { window: win, note, onwindow }: Props = $props();

	function pick(p: WindowPreset) {
		onwindow(p === 'custom' ? checkCustom(win.from, win.to) : presetWindow(p, dayIn(new Date())));
	}

	function setDay(which: 'from' | 'to', v: string) {
		onwindow(checkCustom(which === 'from' ? v : win.from, which === 'to' ? v : win.to));
	}
</script>

<div class="when" role="group" aria-label="Event dates">
	{#each PRESETS as p (p.key)}
		<button class="chip" class:on={win.preset === p.key} aria-pressed={win.preset === p.key} onclick={() => pick(p.key)}>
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
<p class="muted small" data-testid="event-window">Dates: {windowLabel(win)}{note ? `. ${note}` : ''}</p>

<style>
	.when {
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
	}
	.chip {
		border-radius: 999px;
		padding: 0 12px;
		font-size: 0.85rem;
	}
	.chip.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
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
	.small {
		font-size: 0.85rem;
		margin: 6px 0 0;
	}
</style>
