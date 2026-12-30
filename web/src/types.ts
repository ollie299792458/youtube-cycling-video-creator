export type ReviewStatus =
  | "needs_review"
  | "auto_approved"
  | "approved"
  | "skipped"
  | "not_required";

export interface CandidateTimestamp {
  start_seconds: number;
  peak_seconds: number;
  description: string;
}

export interface VideoInferenceMeta {
  confidence_score: number;
  confidence_level: string;
  incident_category: string;
  inferred_summary: string;
  uncertainty_reasons: string[];
  candidate_timestamps: CandidateTimestamp[];
  user_notes?: string | null;
  plate_verified_high_res?: boolean;
  analysis_model?: string | null;
}

export interface ExplanationScreen {
  heading: string;
  body_text: string;
}

export interface RenderJob {
  job_id: string;
  type: "render" | "scan";
  clip_id: string | null;
  status: "queued" | "running" | "completed" | "failed";
  error?: string | null;
}

export interface ClipSummary {
  clip_id: string;
  report_reference: string;
  source_type: string;
  review_status: ReviewStatus;
  effective_status: string;
  completed_exists: boolean;
  uploaded: boolean;
  source_video_name?: string | null;
  incident_date?: string | null;
  vehicle_registration?: string | null;
  suggested_youtube_title: string;
  confidence_score?: number | null;
  confidence_level?: string | null;
  incident_category?: string | null;
  uncertainty_reasons: string[];
  render_job?: RenderJob | null;
}

export interface ClipMetadata {
  report_reference: string;
  incident_date?: string | null;
  location?: string | null;
  vehicle_registration?: string | null;
  vehicle_details?: string | null;
  video_filenames: string[];
  incident_timestamp_seconds?: number | null;
  incident_timestamp?: number | null;
  thumbnail_timestamp?: number | null;
  explanation_screens: ExplanationScreen[];
  suggested_youtube_title: string;
  suggested_youtube_description: string;
  source_type: string;
  review_status: ReviewStatus;
  source_video?: string | null;
  inference?: VideoInferenceMeta | null;
}

export interface ClipDetail {
  clip_id: string;
  metadata: ClipMetadata;
  source_video_exists: boolean;
  source_video_name?: string | null;
  completed_exists: boolean;
  video_info?: {
    duration?: number;
    width?: number;
    height?: number;
    fps?: number;
    has_audio?: boolean;
  } | null;
  render_job?: RenderJob | null;
}

export interface UiConfig {
  card_background_color: string;
  card_text_color: string;
}
