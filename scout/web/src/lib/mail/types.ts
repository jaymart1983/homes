// Data shapes of the mail API (scout/scout/api/mail.py and scout/scout/mail/service.py).
// Each string is text from a mail message. No value is HTML.

export type Scope = 'own' | 'alerts';

export interface Mailbox {
	id: string;
	name: string | null;
	role: string | null;
	parent_id: string | null;
	sort_order: number;
	total_emails: number;
	unread_emails: number;
	total_threads: number;
	unread_threads: number;
}

export interface MailAccount {
	address: string | null;
	read_only: boolean;
	mailboxes: Mailbox[];
}

export interface Mailboxes {
	own: MailAccount;
	alerts: MailAccount | null;
}

export interface Address {
	name: string | null;
	email: string | null;
}

export interface Segment {
	text: string;
	mark: boolean;
}

export interface ThreadRow {
	thread_id: string;
	email_id: string;
	subject: string | null;
	from: Address[];
	preview: string | null;
	received_at: string | null;
	unread: boolean;
	flagged: boolean;
	message_count: number;
	has_attachment: boolean;
	snippet?: Segment[];
	subject_marks?: Segment[];
}

export interface ThreadPage {
	account: Scope;
	mailbox_id: string | null;
	query: string | null;
	position: number;
	total: number | null;
	threads: ThreadRow[];
}

export interface Attachment {
	part_id: string | null;
	name: string | null;
	type: string | null;
	size: number | null;
}

export interface Message {
	id: string;
	thread_id: string;
	mailbox_ids: string[];
	mailbox_roles: string[];
	unread: boolean;
	flagged: boolean;
	from: Address[];
	to: Address[];
	cc: Address[];
	reply_to: Address[];
	subject: string | null;
	sent_at: string | null;
	received_at: string | null;
	message_id: (string | null)[];
	in_reply_to: (string | null)[];
	preview: string | null;
	body_text: string | null;
	body_truncated: boolean;
	has_html: boolean;
	attachments: Attachment[];
}

export interface Thread {
	account: Scope;
	thread_id: string;
	read_only: boolean;
	messages: Message[];
}

export type MoveTarget = 'inbox' | 'archive' | 'junk' | 'trash';
