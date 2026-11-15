// Area research (work package OPT-RESEARCH): types and API calls of Settings > AI agents > Area research.
// The part is optional. The server refuses a new request while the switch is off.
// Each text of a report is AI text. The views show it as plain text only.
import { api } from '../api';

export interface AreaOption {
	id: number;
	name: string;
	kind: string;
	region: string;
}

export interface AreaConfig {
	enabled: boolean;
	agents_paused: boolean;
	week: { used: number; limit: number };
	daily_requests: number;
	question: { min_chars: number; max_chars: number };
	label: string;
	areas: AreaOption[];
}

export interface AreaSource {
	url: string;
	host: string;
	accessed: string | null;
	link: boolean;
	unverified: boolean;
}

export interface AreaItem {
	key: string;
	type: string;
	text: string;
	n: number | null;
	refs: { key: string; n: number }[];
	source: AreaSource | null;
}

export interface AreaSection {
	section: string;
	title: string;
	items: AreaItem[];
}

export interface AreaReport {
	report_id: number;
	model: string;
	word_count: number;
	source_count: number;
	created_at: string | null;
	sections?: AreaSection[];
}

export type AreaStatusCode = 'queued' | 'waiting_week' | 'running' | 'ready' | 'failed' | 'cancelled';

export interface AreaRequest {
	request_id: number;
	job_id: number;
	area: { id: number; name: string } | null;
	question: string;
	requested_by: string | null;
	mine: boolean;
	created_at: string | null;
	status: { code: AreaStatusCode; text: string };
	starts_at: string | null;
	can_cancel: boolean;
	report: AreaReport | null;
	label?: string;
}

export function loadConfig(signal?: AbortSignal): Promise<AreaConfig> {
	return api<AreaConfig>('/api/area-research/config', { signal });
}

export function setEnabled(enabled: boolean): Promise<{ enabled: boolean }> {
	return api('/api/area-research/config', { method: 'PUT', body: { enabled } });
}

export async function loadRequests(signal?: AbortSignal): Promise<AreaRequest[]> {
	return (await api<{ requests: AreaRequest[] }>('/api/area-research', { signal })).requests;
}

export function loadRequest(id: number, signal?: AbortSignal): Promise<AreaRequest> {
	return api<AreaRequest>(`/api/area-research/${id}`, { signal });
}

export function startResearch(question: string, areaId: number | null): Promise<AreaRequest> {
	const body: { question: string; area_id?: number } = { question };
	if (areaId !== null) body.area_id = areaId;
	return api<AreaRequest>('/api/area-research', { method: 'POST', body });
}

export function cancelRequest(id: number): Promise<AreaRequest> {
	return api<AreaRequest>(`/api/area-research/${id}/cancel`, { method: 'POST' });
}

/** Read a request id from the query value "request". Return null for each other value. */
export function requestIdFrom(value: string | null): number | null {
	if (!value || !/^[1-9][0-9]{0,15}$/.test(value)) return null;
	return Number(value);
}

/** True while the cloud agent can still change the request. The page then loads the list again. */
export function isOpen(r: AreaRequest): boolean {
	return r.status.code === 'queued' || r.status.code === 'waiting_week' || r.status.code === 'running';
}
