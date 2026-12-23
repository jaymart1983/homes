<!--
	Saved Areas dropdown of the map (AIR-PLAN section 4, "S5 Map"). It replaces the Utah and Boise buttons.
	A click on an area fits the map to it and selects it. "None" clears the selection.
	"Save current view…" and "Draw area…" ask for a name. Each row has Rename and Delete.
-->
<script lang="ts">
	import { errorText } from '../api';
	import { dismiss } from '../components/dismiss';
	import AddToFiles from '../files/AddToFiles.svelte';
	import ScopeToggle from '../sharing/ScopeToggle.svelte';
	import ShareButton from '../sharing/ShareButton.svelte';
	import type { ShareScope } from '../sharing/api';
	import {
		cleanBounds,
		cleanName,
		createArea,
		deleteArea,
		NAME_MAX,
		areaTitle,
		coverageStatus,
		coverageText,
		nameTaken,
		previewCoverage,
		renameArea,
		type AreaCoverage,
		type Bounds,
		type PolygonGeometry,
		type SavedArea
	} from './savedAreas';

	interface Props {
		areas: SavedArea[];
		selectedId: number | null;
		/** The bounds of the map view now. Null before the map is ready. */
		viewBounds: Bounds | null;
		/** A drawn polygon that waits for its name. */
		pending: PolygonGeometry | null;
		onareas: (areas: SavedArea[]) => void;
		onselect: (area: SavedArea | null) => void;
		ondraw: () => void;
		oncancelpending: () => void;
	}
	let { areas, selectedId, viewBounds, pending, onareas, onselect, ondraw, oncancelpending }: Props = $props();

	const num = new Intl.NumberFormat('en-US');

	let open = $state(false);
	let scope = $state<ShareScope>('all');
	/** The name form: a new view, a drawn polygon or the rename of one area. */
	let form = $state<{ kind: 'view' } | { kind: 'drawn' } | { kind: 'rename'; id: number } | null>(null);
	let name = $state('');
	let error = $state('');
	let busy = $state(false);
	let confirmId = $state<number | null>(null);

	let selected = $derived(areas.find((a) => a.id === selectedId) ?? null);
	let visibleAreas = $derived(
		areas.filter((a) => {
			if (scope === 'mine') return a.mine === true;
			if (scope === 'shared') return a.mine === false;
			return true;
		})
	);

	// Owner, 2026-11-18: a new area joins the data pulls. The name form shows what it adds, for example
	// "Adds about 3 searches a day". The preview saves nothing. A failure shows no line.
	let preview = $state<AreaCoverage | null>(null);
	$effect(() => {
		const kind = form?.kind;
		const shape = kind === 'drawn' && pending ? { geometry: pending } : kind === 'view' && viewBounds ? { bounds: cleanBounds(viewBounds) } : null;
		preview = null;
		if (!shape) return;
		const ctrl = new AbortController();
		previewCoverage(shape, ctrl.signal)
			.then((c) => (preview = c))
			.catch(() => {
				// The save still works. The area row shows its data state after the save.
			});
		return () => ctrl.abort();
	});

	// A drawn polygon opens the name form.
	$effect(() => {
		if (pending) {
			open = true;
			form = { kind: 'drawn' };
			name = '';
			error = '';
		}
	});

	function toggle() {
		open = !open;
		if (!open) reset();
	}

	function reset() {
		if (form?.kind === 'drawn') oncancelpending();
		form = null;
		name = '';
		error = '';
		confirmId = null;
	}

	function close() {
		open = false;
		reset();
	}

	function pick(a: SavedArea | null) {
		onselect(a);
		close();
	}

	function startForm(f: NonNullable<typeof form>, start = '') {
		form = f;
		name = start;
		error = '';
		confirmId = null;
	}

	async function submit(e: SubmitEvent) {
		e.preventDefault();
		if (!form || busy) return;
		const clean = cleanName(name);
		if (!clean) {
			error = `Use 1 to ${NAME_MAX} characters.`;
			return;
		}
		const except = form.kind === 'rename' ? form.id : null;
		if (nameTaken(areas, clean, except)) {
			error = 'This name is in use.';
			return;
		}
		busy = true;
		error = '';
		try {
			if (form.kind === 'rename') {
				const changed = await renameArea(form.id, clean);
				onareas(areas.map((a) => (a.id === changed.id ? changed : a)));
				form = null;
			} else {
				let area: SavedArea;
				if (form.kind === 'drawn') {
					if (!pending) throw new Error('Draw the area again.');
					area = await createArea(clean, { geometry: pending });
				} else {
					if (!viewBounds) throw new Error('The map is not ready.');
					area = await createArea(clean, { bounds: cleanBounds(viewBounds) });
				}
				onareas([...areas, area]);
				form = null;
				oncancelpending();
				pick(area);
			}
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	async function remove(id: number) {
		busy = true;
		error = '';
		try {
			await deleteArea(id);
			onareas(areas.filter((a) => a.id !== id));
			if (selectedId === id) onselect(null);
			confirmId = null;
		} catch (err) {
			error = errorText(err);
		} finally {
			busy = false;
		}
	}

	function draw() {
		close();
		ondraw();
	}

</script>

<!-- A press outside or Escape closes the menu. A drawn area that waits for its name keeps the menu open. -->
<div class="areas" use:dismiss={{ onclose: close, enabled: open && form?.kind !== 'drawn' }}>
	<button class="trigger" class:on={!!selected} aria-haspopup="true" aria-expanded={open} onclick={toggle} data-testid="saved-areas">
		<span class="label">{selected?.name ?? 'All areas'}</span>
		<span class="caret" aria-hidden="true">▾</span>
	</button>
	{#if open}
		<div class="menu" role="group" aria-label="Saved areas" data-testid="saved-areas-menu">
			<div class="area-scope">
				<ScopeToggle value={scope} onchange={(next) => (scope = next)} label="Filter saved areas" />
			</div>
			<ul>
				<li>
					<button class="row" class:current={selectedId === null} onclick={() => pick(null)} data-testid="area-none">None</button>
				</li>
				{#each visibleAreas as a (a.id)}
					<li class="item" data-area={a.name}>
						{#if form?.kind === 'rename' && form.id === a.id}
							<form class="name" onsubmit={submit}>
								<input aria-label="Area name" bind:value={name} maxlength={NAME_MAX} />
								<button type="submit" disabled={busy}>Save</button>
								<button type="button" onclick={() => (form = null)}>Cancel</button>
							</form>
						{:else if confirmId === a.id}
							<span class="ask">Delete {a.name}?</span>
							<button class="danger" disabled={busy} onclick={() => remove(a.id)}>Delete</button>
							<button onclick={() => (confirmId = null)}>Keep</button>
						{:else}
							<button class="row" class:current={selectedId === a.id} onclick={() => pick(a)} title={areaTitle(a, num.format(a.listing_count))}>
								<span class="name-text">{a.name}</span>
								{#if a.mine === false && a.owner_name}<span class="owner-tag">{a.owner_name}</span>{/if}
								{#if a.source === 'air' || a.source === 'aif'}<span class="ai" aria-label={a.source === 'air' ? 'by AiR' : 'by AiF'} data-testid="area-ai">✦</span>{/if}
								{#if coverageStatus(a)}<span class="status" class:loading={a.coverage?.data === 'loading'} title={a.coverage?.note ?? ''} data-testid="area-status">{coverageStatus(a)}</span>{/if}
								<span class="count">{num.format(a.listing_count)}</span>
								{#if a.coverage?.parcels === false}<span class="sub" data-testid="area-parcels">No parcel data for this county</span>{/if}
							</button>
							{#if a.mine !== false && a.created_by !== null}
								<ShareButton itemType="saved_area" itemId={a.id} title={`Share ${a.name}`} compact />
							{/if}
							{#if a.access !== 'view'}
								<button class="icon" aria-label={`Rename ${a.name}`} title="Rename" onclick={() => startForm({ kind: 'rename', id: a.id }, a.name)}>✎</button>
							{/if}
							{#if a.mine !== false}
								<button class="icon" aria-label={`Delete ${a.name}`} title="Delete" onclick={() => ((confirmId = a.id), (form = null))}>×</button>
							{/if}
						{/if}
					</li>
				{/each}
			</ul>
			{#if form && form.kind !== 'rename'}
				<form class="name new" onsubmit={submit}>
					<label for="area-name">{form.kind === 'drawn' ? 'Name the drawn area' : 'Name this view'}</label>
					<div class="line">
						<!-- svelte-ignore a11y_autofocus -->
						<input id="area-name" bind:value={name} maxlength={NAME_MAX} autofocus />
						<button type="submit" class="primary" disabled={busy}>Save</button>
						<button type="button" onclick={reset}>Cancel</button>
					</div>
					{#if preview}<p class="cov" title={preview.note ?? 'Listings, places and events of the area are pulled each day.'} data-testid="area-coverage-preview">{coverageText(preview)}</p>{/if}
				</form>
			{:else}
				<div class="actions">
					{#if selected}<AddToFiles link={{ saved_area_id: selected.id }} title={selected.name} kind="neighborhood" />{/if}
					<button onclick={() => startForm({ kind: 'view' })} disabled={!viewBounds}>Save current view…</button>
					<button onclick={draw} title="Click to add points. Segments snap to nearby roads and rivers. Click the first point or double-click to finish.">Draw area…</button>
				</div>
			{/if}
			{#if error}<p class="error" role="alert">{error}</p>{/if}
		</div>
	{/if}
</div>

<style>
	.area-scope {
		padding: 6px 8px 4px;
		border-bottom: 1px solid var(--border);
	}
	.owner-tag {
		font-size: 0.72rem;
		color: var(--muted);
		flex: none;
	}
	.ai {
		color: var(--accent);
		font-size: 0.8rem;
		flex: none;
	}
	.areas {
		position: relative;
		/* The search box shrinks first. A long area name ends with an ellipsis. */
		flex: 0 0 auto;
		min-width: 0;
		max-width: min(160px, 38vw);
	}
	.trigger {
		display: inline-flex;
		align-items: center;
		gap: 6px;
		max-width: 100%;
		border-radius: 999px;
		padding: 0 12px;
		box-shadow: var(--shadow);
		font-size: 0.9rem;
	}
	.trigger.on {
		border-color: var(--accent);
		color: var(--accent);
		font-weight: 600;
	}
	.label {
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.caret {
		font-size: 0.75rem;
	}
	.menu {
		position: absolute;
		z-index: 30;
		top: calc(100% + 4px);
		left: 0;
		width: min(320px, calc(100vw - 16px));
		max-height: 70vh;
		overflow-y: auto;
		background: var(--surface);
		border: 1px solid var(--border);
		border-radius: var(--radius);
		box-shadow: var(--shadow);
		padding: 6px;
	}
	/* Phone: the menu uses the width of the screen, so it never goes past the right edge. */
	@media (max-width: 599px) {
		.menu {
			position: fixed;
			top: calc(var(--safe-top) + 60px);
			left: 8px;
			right: 8px;
			width: auto;
		}
	}
	ul {
		list-style: none;
		margin: 0;
		padding: 0;
	}
	li {
		display: flex;
		align-items: center;
		gap: 4px;
	}
	.row {
		flex: 1;
		min-width: 0;
		display: flex;
		align-items: center;
		justify-content: space-between;
		flex-wrap: wrap;
		column-gap: 8px;
		row-gap: 0;
		border: none;
		background: none;
		text-align: left;
		padding: 0 10px;
	}
	.row:hover {
		background: var(--surface-2);
	}
	.row.current {
		color: var(--accent);
		font-weight: 600;
	}
	.name-text {
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.status {
		flex: none;
		margin-left: auto;
		color: var(--text-2);
		font-size: 0.75rem;
		font-weight: 400;
	}
	.status.loading {
		color: var(--accent);
	}
	.sub {
		flex-basis: 100%;
		margin-top: -6px;
		color: var(--text-2);
		font-size: 0.72rem;
		font-weight: 400;
	}
	.cov {
		margin: 2px 0 0;
		color: var(--text-2);
		font-size: 0.8rem;
	}
	.count {
		color: var(--text-2);
		font-size: 0.8rem;
		font-weight: 400;
	}
	.icon {
		flex: none;
		width: var(--touch);
		padding: 0;
		border: none;
		background: none;
		font-size: 1.1rem;
		color: var(--text-2);
	}
	.ask {
		flex: 1;
		min-width: 0;
		padding-left: 10px;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.danger {
		color: var(--danger);
	}
	.actions {
		display: flex;
		flex-direction: column;
		gap: 4px;
		border-top: 1px solid var(--border);
		margin-top: 6px;
		padding-top: 6px;
	}
	.actions button {
		text-align: left;
		border: none;
		background: none;
		padding: 0 10px;
	}
	.actions button:hover {
		background: var(--surface-2);
	}
	.name {
		display: flex;
		gap: 4px;
		flex: 1;
		min-width: 0;
	}
	.name.new {
		flex-direction: column;
		border-top: 1px solid var(--border);
		margin-top: 6px;
		padding-top: 8px;
	}
	.name.new label {
		font-size: 0.85rem;
		color: var(--text-2);
	}
	.line {
		display: flex;
		gap: 4px;
	}
	.name input {
		flex: 1;
		min-width: 0;
	}
	.primary {
		background: var(--accent);
		color: var(--accent-text);
		border-color: var(--accent);
	}
	.error {
		margin: 6px 4px 0;
		color: var(--danger);
		font-size: 0.85rem;
	}
</style>
