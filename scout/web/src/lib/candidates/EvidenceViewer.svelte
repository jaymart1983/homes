<!--
	Evidence gallery of one chip (subsystem-ai-agents.md section 8.2, work package AG-9).
	- The viewer finds each photo by its photo_key (lib/gallery/evidence.ts). A reorder does not break it.
	- The caption shows the reason, the confidence, the model and the date.
	- A region box has the label "approximate". A gone photo shows "photo removed" and keeps the reason.
	- Each image comes from the signed proxy host, with loading="lazy" and referrerpolicy="no-referrer".
-->
<script lang="ts">
	import { errorText } from '../api';
	import { date } from '../format';
	import { loadEvidence, locate, type EvidenceData } from '../gallery/evidence';
	import { proxyImage } from '../listing/links';
	import { VERDICT_TEXT, type Chip } from './candidates';

	interface Props {
		listingId: number;
		chip: Chip;
		onclose: () => void;
	}
	let { listingId, chip, onclose }: Props = $props();

	let data = $state<EvidenceData | null>(null);
	let error = $state('');
	let index = $state(0);

	$effect(() => {
		const id = listingId;
		data = null;
		error = '';
		index = 0;
		const ctrl = new AbortController();
		loadEvidence(id, ctrl.signal)
			.then((r) => (data = r))
			.catch((err) => {
				if (!ctrl.signal.aborted) error = errorText(err);
			});
		return () => ctrl.abort();
	});

	let current = $derived(chip.evidence[index] ?? null);
	let found = $derived(current && data ? locate(current.photo_key, data.keys, data.photos) : null);

	function onkey(e: KeyboardEvent) {
		if (e.key === 'Escape') onclose();
	}
</script>

<svelte:window onkeydown={onkey} />

<div class="veil" role="dialog" aria-modal="true" aria-label={`Evidence for ${chip.label}`} data-testid="evidence-viewer">
	<div class="box">
		<button class="close" onclick={onclose} aria-label="Close">×</button>
		<h3>{chip.label}: {VERDICT_TEXT[chip.verdict] ?? chip.verdict}</h3>
		{#if chip.evidence.length === 0}
			<p class="muted" data-testid="evidence-none">No evidence photo.</p>
		{:else if error}
			<p class="error" role="alert">{error}</p>
		{:else if !data || !found || !current}
			<p class="muted">Loading the photo…</p>
		{:else if found.status === 'removed'}
			<p class="removed" data-testid="evidence-removed">photo removed</p>
		{:else if found.status === 'unavailable'}
			<p class="muted" data-testid="evidence-unavailable">{data.note || 'Scout has no photo URL for this photo.'}</p>
		{:else}
			<div class="frame">
				<img src={proxyImage(found.photo.medium)} alt={`Evidence photo for ${chip.label}`} loading="lazy" referrerpolicy="no-referrer" data-testid="evidence-photo" data-seq={found.photo.seq} data-photo-key={current.photo_key} />
				{#if current.box}
					<span
						class="region"
						data-testid="evidence-box"
						style:left={`${current.box.x * 100}%`}
						style:top={`${current.box.y * 100}%`}
						style:width={`${current.box.w * 100}%`}
						style:height={`${current.box.h * 100}%`}><span class="tag">approximate</span></span
					>
				{/if}
			</div>
			{#if current.region}<p class="small" data-testid="evidence-region">Region (approximate): {current.region}</p>{/if}
		{/if}
		{#if chip.evidence.length > 1}
			<div class="pager">
				<button disabled={index === 0} onclick={() => (index -= 1)}>Previous</button>
				<span class="muted small">Photo {index + 1} of {chip.evidence.length}</span>
				<button disabled={index >= chip.evidence.length - 1} onclick={() => (index += 1)}>Next</button>
			</div>
		{/if}
		<dl class="caption" data-testid="evidence-caption">
			<dt>Reason</dt>
			<dd>{chip.reason}</dd>
			<dt>Confidence</dt>
			<dd>{chip.confidence}</dd>
			<dt>Model</dt>
			<dd>{chip.model} ({chip.stage === 'verify' ? 'verified' : 'screen only'})</dd>
			<dt>Date</dt>
			<dd>{date(chip.created_at) ?? 'Unknown'}</dd>
		</dl>
	</div>
</div>

<style>
	.veil {
		position: fixed;
		inset: 0;
		z-index: 40;
		background: rgba(0, 0, 0, 0.55);
		display: flex;
		align-items: center;
		justify-content: center;
		padding: 12px;
	}
	.box {
		position: relative;
		background: var(--surface);
		border-radius: var(--radius);
		padding: 16px;
		width: min(640px, 100%);
		max-height: 100%;
		overflow-y: auto;
	}
	h3 {
		padding-right: 44px;
	}
	.close {
		position: absolute;
		top: 4px;
		right: 4px;
		width: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.6rem;
	}
	.frame {
		position: relative;
	}
	.frame img {
		display: block;
		width: 100%;
		aspect-ratio: 3 / 2;
		object-fit: contain;
		background: var(--surface-2);
		border-radius: 6px;
	}
	.region {
		position: absolute;
		border: 2px dashed #ffd54a;
		box-sizing: border-box;
		pointer-events: none;
	}
	.tag {
		position: absolute;
		left: 0;
		top: 0;
		background: #ffd54a;
		color: #1d1f22;
		font-size: 0.7rem;
		padding: 0 4px;
	}
	.removed {
		background: var(--surface-2);
		border-radius: 6px;
		padding: 32px 12px;
		text-align: center;
		color: var(--text-2);
	}
	.pager {
		display: flex;
		align-items: center;
		justify-content: space-between;
		gap: 8px;
		margin-top: 8px;
	}
	.caption {
		display: grid;
		grid-template-columns: max-content 1fr;
		gap: 4px 12px;
		font-size: 0.9rem;
		margin: 12px 0 8px;
	}
	.caption dt {
		color: var(--text-2);
	}
	.caption dd {
		margin: 0;
	}
	.small {
		font-size: 0.85rem;
	}
</style>
