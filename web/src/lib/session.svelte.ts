// Session state of the web app. The server holds the session. This store only mirrors it.
import { api, ApiError, onUnauthorized } from './api';

export interface SSOApp {
	slug: string;
	name: string;
	origin: string;
}

export interface User {
	id: number;
	username: string;
	email?: string | null;
	display_name: string | null;
	avatar_url?: string;
	role: 'admin' | 'member';
	totp_enrolled: boolean;
	sso_enabled?: boolean;
	sso_apps?: SSOApp[];
}

export interface AuthConfig {
	google_enabled: boolean;
	password_enabled: boolean;
	dev_login_enabled: boolean;
	turnstile_enabled?: boolean;
	turnstile_site_key?: string;
	sso_enabled?: boolean;
}

const DEFAULT_AUTH_CONFIG: AuthConfig = {
	google_enabled: false,
	password_enabled: true,
	dev_login_enabled: false,
	turnstile_enabled: false,
	turnstile_site_key: '',
	sso_enabled: false
};

type Phase = 'loading' | 'anonymous' | 'ready' | 'offline';

class Session {
	phase = $state<Phase>('loading');
	user = $state<User | null>(null);
	authConfig = $state<AuthConfig>(DEFAULT_AUTH_CONFIG);

	get ssoEnabled(): boolean {
		return Boolean(this.user?.sso_enabled);
	}

	get ssoApps(): SSOApp[] {
		return this.user?.sso_apps ?? [];
	}

	async loadAuthConfig(): Promise<void> {
		try {
			this.authConfig = await api<AuthConfig>('/api/auth/config', { quiet401: true });
		} catch {
			this.authConfig = DEFAULT_AUTH_CONFIG;
		}
	}

	async load(): Promise<void> {
		try {
			this.user = await api<User>('/api/auth/me', { quiet401: true });
			this.phase = 'ready';
		} catch (err) {
			this.user = null;
			this.phase = err instanceof ApiError && err.status === 401 ? 'anonymous' : 'offline';
			if (this.phase === 'anonymous') {
				await this.loadAuthConfig();
			}
		}
	}

	signedIn(user: User): void {
		this.user = user;
		this.phase = 'ready';
	}

	signedOut(): void {
		this.user = null;
		this.phase = 'anonymous';
		void this.loadAuthConfig();
	}
}

export const session = new Session();

onUnauthorized(() => session.signedOut());
