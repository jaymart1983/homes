<!-- App shell: session gate, then the five destinations. The app runs at the site root. -->
<script lang="ts">
	import '../app.css';
	import { onMount, type Snippet } from 'svelte';
	import Login from '../lib/components/Login.svelte';
	import NavBar from '../lib/components/NavBar.svelte';
	import { session } from '../lib/session.svelte';
	import { theme } from '../lib/theme.svelte';

	let { children }: { children: Snippet } = $props();

	onMount(() => {
		theme.init();
		session.load();
	});
</script>

{#if session.phase === 'loading'}
	<main class="center"><p class="muted">Loading…</p></main>
{:else if session.phase === 'offline'}
	<main class="center">
		<div class="card">
			<p>The app cannot reach the server.</p>
			<button class="primary" onclick={() => session.load()}>Try again</button>
		</div>
	</main>
{:else if session.phase === 'anonymous'}
	<Login />
{:else}
	<NavBar />
	<div class="content">{@render children()}</div>
{/if}

<style>
	.center {
		min-height: 100%;
		display: grid;
		place-items: center;
		padding: 16px;
	}
	.content {
		position: fixed;
		inset: 0;
		overflow-y: auto;
		-webkit-overflow-scrolling: touch;
	}
	@media (max-width: 799px) {
		.content {
			bottom: calc(var(--nav-h) + var(--safe-bottom));
		}
	}
	@media (min-width: 800px) {
		.content {
			left: calc(var(--rail-w) + var(--safe-left));
		}
	}
</style>
