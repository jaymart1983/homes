<!--
	The AiR and AiF mascot: a small glassy bubble with eyes and an antenna (owner, 2026-11-18).
	kind "air" is teal, kind "aif" is violet. The mascot blinks when idle. It looks around, squishes and
	makes thought dots while it works (state "thinking"). A dot at the top right marks an unread reply.
	prefers-reduced-motion stops each animation. The thought dots then show still.
-->
<script lang="ts">
	interface Props {
		kind?: 'air' | 'aif';
		thinking?: boolean;
		unread?: boolean;
		/** The width and height in pixels. */
		size?: number;
	}
	let { kind = 'air', thinking = false, unread = false, size = 56 }: Props = $props();

	const uid = $props.id();
	const body = `m-body-${uid}`;
	const gloss = `m-gloss-${uid}`;
</script>

<svg
	class="mascot"
	class:thinking
	data-kind={kind}
	data-state={thinking ? 'thinking' : 'idle'}
	width={size}
	height={size}
	viewBox="0 0 64 64"
	aria-hidden="true"
	focusable="false"
>
	<defs>
		<radialGradient id={body} cx="38%" cy="30%" r="75%">
			<stop offset="0%" class="s0" />
			<stop offset="55%" class="s1" />
			<stop offset="100%" class="s2" />
		</radialGradient>
		<linearGradient id={gloss} x1="0" y1="0" x2="0" y2="1">
			<stop offset="0%" stop-color="#fff" stop-opacity="0.85" />
			<stop offset="100%" stop-color="#fff" stop-opacity="0" />
		</linearGradient>
	</defs>
	<ellipse class="shadow" cx="32" cy="60" rx="15" ry="2.6" />
	<g class="float">
		<g class="squish">
			<path class="antenna" d="M32 13 C32 9 34 6 38 4.5" />
			<circle class="bulb" cx="39" cy="4.2" r="3" />
			<path
				class="body"
				fill={`url(#${body})`}
				d="M32 12 C46 12 55 21.5 55 34.5 C55 47 45.5 56 32 56 C18.5 56 9 47 9 34.5 C9 21.5 18 12 32 12 Z"
			/>
			<ellipse cx="23.5" cy="21" rx="9" ry="5" fill={`url(#${gloss})`} transform="rotate(-24 23.5 21)" />
			<circle class="glint" cx="44" cy="22" r="1.6" />
			<ellipse class="cheek" cx="18.5" cy="40" rx="3.6" ry="2.2" />
			<ellipse class="cheek" cx="45.5" cy="40" rx="3.6" ry="2.2" />
			<g class="eyes">
				<g class="lids">
					<ellipse class="eye" cx="25" cy="33" rx="3.4" ry="4.4" />
					<ellipse class="eye" cx="39" cy="33" rx="3.4" ry="4.4" />
					<circle class="spark" cx="26.2" cy="31.4" r="1.15" />
					<circle class="spark" cx="40.2" cy="31.4" r="1.15" />
				</g>
			</g>
			{#if thinking}
				<ellipse class="mouth-o" cx="32" cy="42.5" rx="2" ry="2.3" />
			{:else}
				<path class="mouth" d="M28.2 41 Q32 44.6 35.8 41" />
			{/if}
		</g>
		{#if thinking}
			<g class="think" data-testid="mascot-thinking">
				<circle cx="50" cy="14" r="1.7" />
				<circle cx="55" cy="9" r="2.3" />
				<circle cx="60" cy="3.5" r="2.9" />
			</g>
		{/if}
	</g>
	{#if unread}
		<circle class="unread" data-testid="mascot-unread" cx="53" cy="17" r="5.2" />
	{/if}
</svg>

<style>
	.mascot {
		--m-h: 188;
		display: block;
		overflow: visible;
	}
	.mascot[data-kind='aif'] {
		--m-h: 272;
	}
	.s0 {
		stop-color: hsl(var(--m-h) 90% 92%);
		stop-opacity: 0.92;
	}
	.s1 {
		stop-color: hsl(var(--m-h) 70% 66%);
		stop-opacity: 0.8;
	}
	.s2 {
		stop-color: hsl(var(--m-h) 62% 44%);
		stop-opacity: 0.86;
	}
	.body {
		stroke: hsl(var(--m-h) 60% 30% / 0.45);
		stroke-width: 1.2;
	}
	.shadow {
		fill: rgba(0, 0, 0, 0.18);
	}
	.antenna {
		fill: none;
		stroke: hsl(var(--m-h) 55% 34% / 0.8);
		stroke-width: 1.8;
		stroke-linecap: round;
	}
	.bulb {
		fill: hsl(var(--m-h) 95% 78%);
		stroke: hsl(var(--m-h) 60% 34% / 0.7);
		stroke-width: 1;
	}
	.glint {
		fill: #fff;
		opacity: 0.7;
	}
	.cheek {
		fill: #ff8fa3;
		opacity: 0.38;
	}
	.eye {
		fill: #17202b;
	}
	.spark {
		fill: #fff;
	}
	.mouth {
		fill: none;
		stroke: #17202b;
		stroke-width: 1.7;
		stroke-linecap: round;
	}
	.mouth-o {
		fill: #17202b;
		opacity: 0.85;
	}
	.think circle {
		fill: hsl(var(--m-h) 80% 88%);
		stroke: hsl(var(--m-h) 55% 38% / 0.7);
		stroke-width: 0.9;
	}
	.unread {
		fill: var(--danger, #d32f2f);
		stroke: var(--surface, #fff);
		stroke-width: 2;
	}

	/* Motion. Each moving part uses its own box as the origin. */
	.float,
	.squish,
	.eyes,
	.lids,
	.bulb,
	.think circle,
	.unread {
		transform-box: fill-box;
		transform-origin: center;
	}
	.float {
		animation: m-float 4.6s ease-in-out infinite;
	}
	.lids {
		animation: m-blink 5.4s ease-in-out infinite;
	}
	.unread {
		animation: m-pop 0.35s cubic-bezier(0.34, 1.56, 0.64, 1);
	}
	.thinking .float {
		animation-duration: 2.2s;
	}
	.thinking .squish {
		transform-origin: 50% 100%;
		animation: m-squish 1.1s ease-in-out infinite;
	}
	.thinking .eyes {
		animation: m-look 1.8s ease-in-out infinite;
	}
	.thinking .lids {
		animation: none;
	}
	.thinking .bulb {
		animation: m-glow 0.9s ease-in-out infinite;
	}
	.think circle {
		opacity: 0;
		animation: m-rise 1.5s ease-in-out infinite;
	}
	.think circle:nth-child(2) {
		animation-delay: 0.2s;
	}
	.think circle:nth-child(3) {
		animation-delay: 0.4s;
	}
	@keyframes m-float {
		50% {
			transform: translateY(-2.5px);
		}
	}
	@keyframes m-blink {
		0%,
		92%,
		97%,
		100% {
			transform: scaleY(1);
		}
		94.5% {
			transform: scaleY(0.08);
		}
	}
	@keyframes m-squish {
		50% {
			transform: scale(1.04, 0.95);
		}
	}
	@keyframes m-look {
		0%,
		100% {
			transform: translate(-1.6px, -1.8px);
		}
		50% {
			transform: translate(1.6px, -1.8px);
		}
	}
	@keyframes m-glow {
		50% {
			transform: scale(1.35);
			fill: hsl(var(--m-h) 100% 88%);
		}
	}
	@keyframes m-rise {
		0% {
			opacity: 0;
			transform: translateY(3px) scale(0.6);
		}
		35%,
		70% {
			opacity: 1;
			transform: translateY(0) scale(1);
		}
		100% {
			opacity: 0;
			transform: translateY(-2px) scale(0.9);
		}
	}
	@keyframes m-pop {
		from {
			transform: scale(0);
		}
	}
	@media (prefers-reduced-motion: reduce) {
		.float,
		.squish,
		.eyes,
		.lids,
		.bulb,
		.unread,
		.thinking .float,
		.thinking .squish,
		.thinking .eyes,
		.thinking .bulb,
		.think circle {
			animation: none;
		}
		.think circle {
			opacity: 1;
		}
	}
</style>
