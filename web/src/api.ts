import type { ClipDetail, ClipMetadata, ClipSummary, ExplanationScreen, RenderJob, UiConfig } from "./types";

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error((data as { error?: string }).error || `Request failed (${res.status})`);
  }
  return data as T;
}

export async function fetchUiConfig(): Promise<UiConfig> {
  return requestJson<UiConfig>("/api/config");
}

export async function fetchItems(status = "all"): Promise<ClipSummary[]> {
  const data = await requestJson<{ items: ClipSummary[] }>(
    `/api/items?status=${encodeURIComponent(status)}`
  );
  return data.items;
}

export async function fetchItemDetail(clipId: string): Promise<ClipDetail> {
  return requestJson<ClipDetail>(`/api/items/${encodeURIComponent(clipId)}`);
}

export async function saveItem(
  clipId: string,
  payload: Partial<ClipMetadata> & { user_notes?: string | null }
): Promise<ClipMetadata> {
  const data = await requestJson<{ metadata: ClipMetadata }>(
    `/api/items/${encodeURIComponent(clipId)}/save`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
  return data.metadata;
}

export async function renderItem(
  clipId: string,
  payload: Partial<ClipMetadata> & { user_notes?: string | null }
): Promise<RenderJob> {
  return requestJson<RenderJob>(
    `/api/items/${encodeURIComponent(clipId)}/render`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }
  );
}

export async function generateCopyFromNotes(
  clipId: string,
  payload: {
    user_notes: string;
    vehicle_registration?: string | null;
    incident_date?: string | null;
    incident_timestamp?: number | null;
    inspect_frames?: boolean;
  }
): Promise<{
  vehicle_registration?: string | null;
  vehicle_details?: string | null;
  explanation_screens: ExplanationScreen[];
  suggested_youtube_title: string;
  suggested_youtube_description: string;
}> {
  return requestJson(`/api/items/${encodeURIComponent(clipId)}/generate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function readPlateAtTimestamp(
  clipId: string,
  timestamp: number
): Promise<{
  plate_readable: boolean;
  vehicle_registration?: string | null;
  vehicle_details?: string | null;
  confidence: number;
  notes: string;
}> {
  return requestJson(`/api/items/${encodeURIComponent(clipId)}/read-plate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ timestamp }),
  });
}

export async function fetchJobs(): Promise<RenderJob[]> {
  const data = await requestJson<{ jobs: RenderJob[] }>("/api/jobs");
  return data.jobs;
}

export async function triggerScanUnreported(analyzeOnly = false): Promise<RenderJob> {
  return requestJson<RenderJob>("/api/scan-unreported", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ analyze_only: analyzeOnly }),
  });
}
