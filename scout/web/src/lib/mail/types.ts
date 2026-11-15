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

/** The answer of a move request. "moved" holds the ID of each message that the backend moved. */
export interface MoveResult {
	moved: string[];
	mailbox_id: string;
	role: string | null;
}

// ---------------------------------------------------------------- compose (scout/scout/api/mail_compose.py)

export interface ComposeLimits {
	max_message_bytes: number;
	max_attachments_bytes: number;
	max_attachments: number;
	max_recipients: number;
	max_subject_chars: number;
	max_body_bytes: number;
	max_sends_per_day: number;
}

/** One recipient of a draft. The backend refuses an address that is not plain ASCII. */
export interface Recipient {
	email: string;
	name?: string | null;
}

export interface DraftAttachment {
	blob_id: string;
	name: string | null;
	type: string | null;
	size: number | null;
}

export interface ReplyRef {
	account: Scope;
	email_id: string;
}

export interface DraftBody {
	to: Recipient[];
	cc: Recipient[];
	bcc: Recipient[];
	subject: string;
	body: string;
	attachments: { blob_id: string; name: string; type: string }[];
	reply?: ReplyRef;
	replace_id?: string;
}

export interface DraftSaved {
	draft_id: string;
	size: number;
	attachments_bytes: number;
	/** The stored attachments, in the order of the request. Each stored part has a new blob ID. */
	attachments?: DraftAttachment[];
	saved_at: string;
}

export interface Draft {
	draft_id: string;
	to: Address[];
	cc: Address[];
	bcc: Address[];
	subject: string;
	body_text: string;
	attachments: DraftAttachment[];
	attachments_bytes: number;
	size: number | null;
	in_reply_to: string[];
	saved_at: string | null;
	/** null, "sending", "sent" or "failed". A draft in the send step cannot change. */
	send_state: string | null;
}

export interface Uploaded {
	blob_id: string;
	size: number;
	type: string | null;
}

export interface SendResult {
	status: 'sent' | 'sending';
	duplicate: boolean;
	email_id: string;
}
