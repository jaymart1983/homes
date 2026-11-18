<!-- One AiR thread (AIR-PLAN 3.2 and 3.5). Stub of PR-0. Owner: stream S3 (AiR).
	fileId: the thread of this File. No fileId: the main thread of the user.
	compact: the small form inside a File. -->
<script lang="ts">
	interface Props {
		fileId?: number;
		compact?: boolean;
	}
	let { fileId, compact = false }: Props = $props();
</script>

<section class="air-thread" class:compact data-testid="air-thread" data-file-id={fileId ?? ''}></section>

<style>
	.air-thread {
		display: none;
	}
</style>
