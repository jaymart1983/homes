<!-- Login: delegates to standardized @mwap/ui v0.11.0 SignInCard (Continue with Google, Discoverable Passkey, Other sign-in methods, Turnstile, allowlisted ?auth_error= alerts). -->
<script lang="ts">
	import SignInCard from '../../../vendor/mwap-ui/src/lib/components/SignInCard.svelte';
	import { session } from '../session.svelte';

	const nextPath = $derived.by(() => {
		if (typeof window === 'undefined') return '/';
		const url = new URL(window.location.href);
		url.searchParams.delete('auth_error');
		if (url.pathname === '/' || url.pathname === '/login') {
			const inner = url.searchParams.get('next')?.trim() ?? '';
			if (inner.startsWith('/') && !inner.startsWith('//')) return inner;
		}
		return `${url.pathname}${url.search}` || '/';
	});

	function handleSignedIn() {
		void session.load();
	}
</script>

<SignInCard
	appName="Homes"
	tagline="Sign in with your invited account to continue."
	logoSrc="/logo.svg"
	{nextPath}
	devLogin={session.authConfig.dev_login_enabled}
	onSignedIn={handleSignedIn}
	onDevSignedIn={handleSignedIn}
/>
