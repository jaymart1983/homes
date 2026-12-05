// Shared state of the area report map layer (work package AI-8b).
// The area report of the open listing panel sets the features. The map view draws them.
// The state is empty when no listing panel is open.
import { EMPTY, type FeatureCollection } from './layers';
import { reportOverlay } from './layers/areaReport';

export const areaReportOverlay = $state<{ data: FeatureCollection }>({ data: EMPTY });

export function showAreaReport(fc: FeatureCollection | null): void {
	areaReportOverlay.data = reportOverlay(fc);
}

export function clearAreaReport(): void {
	areaReportOverlay.data = EMPTY;
}
