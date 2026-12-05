// Session state of the web app. The server holds the session. This store only mirrors it.
import { api, ApiError, onUnauthorized } from './api';

export interface User {
	id: number;
	username: string;
	display_name: string | null;
	role: 'admin' | 'member';
	totp_enrolled: boolean;
}

type Phase = 'loading' | 'anonymous' | 'ready' | 'offline';

class Session {
	phase = $state<Phase>('loading');
	user = $state<User | null>(null);

	async load(): Promise<void> {
		try {
			this.user = await api<User>('/api/auth/me', { quiet401: true });
			this.phase = 'ready';
		} catch (err) {
			this.user = null;
			this.phase = err instanceof ApiError && err.status === 401 ? 'anonymous' : 'offline';
		}
	}

	signedIn(user: User): void {
		this.user = user;
		this.phase = 'ready';
	}

	signedOut(): void {
		this.user = null;
		this.phase = 'anonymous';
	}
}

export const session = new Session();

onUnauthorized(() => session.signedOut());
