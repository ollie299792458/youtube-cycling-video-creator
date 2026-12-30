import React from "react";
import type { ClipDetail, ExplanationScreen } from "../types";
import { SlidePreview } from "./SlidePreview";

export interface ReviewDraft {
  user_notes: string;
  vehicle_registration: string;
  incident_date: string;
  incident_timestamp: string;
  thumbnail_timestamp: string;
  explanation_screens: ExplanationScreen[];
  suggested_youtube_title: string;
  suggested_youtube_description: string;
  inspect_frames: boolean;
}

interface ReviewFormProps {
  detail: ClipDetail;
  draft: ReviewDraft;
  cardBgColor: string;
  cardTextColor: string;
  busy: boolean;
  generating: boolean;
  statusMessage: string | null;
  errorMessage: string | null;
  onChange: (next: ReviewDraft) => void;
  onGenerateFromNotes: () => void;
  onApproveSave: () => void;
  onApproveRender: () => void;
  onSkip: () => void;
}

export const ReviewForm: React.FC<ReviewFormProps> = ({
  detail,
  draft,
  cardBgColor,
  cardTextColor,
  busy,
  generating,
  statusMessage,
  errorMessage,
  onChange,
  onGenerateFromNotes,
  onApproveSave,
  onApproveRender,
  onSkip,
}) => {
  const inf = detail.metadata.inference;

  const updateSlide = (idx: number, text: string) => {
    const next = draft.explanation_screens.map((s, i) =>
      i === idx ? { ...s, heading: "", body_text: text } : s
    );
    onChange({ ...draft, explanation_screens: next });
  };

  const addSlide2 = () => {
    if (draft.explanation_screens.length >= 2) return;
    onChange({
      ...draft,
      explanation_screens: [...draft.explanation_screens, { heading: "", body_text: "" }],
    });
  };

  const removeSlide2 = () => {
    if (draft.explanation_screens.length <= 1) return;
    onChange({
      ...draft,
      explanation_screens: [draft.explanation_screens[0]],
    });
  };

  return (
    <div className="card">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
        <div>
          <strong style={{ fontSize: 15 }}>{detail.source_video_name || detail.clip_id}</strong>
          <div style={{ fontSize: 12, color: "var(--muted)" }}>
            Status: <strong>{detail.metadata.review_status}</strong>
            {detail.completed_exists ? " · MP4 rendered" : ""}
            {inf ? ` · Confidence: ${Math.round(inf.confidence_score * 100)}% (${inf.incident_category})` : ""}
          </div>
        </div>
      </div>

      {inf?.inferred_summary && (
        <div className="banner info">
          <strong>Gemini Summary:</strong> {inf.inferred_summary}
        </div>
      )}

      {inf && inf.uncertainty_reasons.length > 0 && (
        <div className="reason-chips">
          {inf.uncertainty_reasons.map((r, i) => (
            <span key={i} className="reason-chip">
              {r}
            </span>
          ))}
        </div>
      )}

      {errorMessage && <div className="banner error">{errorMessage}</div>}
      {statusMessage && <div className="banner info">{statusMessage}</div>}

      <div>
        <div className="field-label">
          <span>What happened? (type quick notes, then generate slides)</span>
        </div>
        <textarea
          className="textarea"
          placeholder="e.g. Dark hatchback squeezed past under 1m before the pinch point at 1:14, plate AB12 CDE"
          value={draft.user_notes}
          onChange={(e) => onChange({ ...draft, user_notes: e.target.value })}
        />
        <div className="btn-row" style={{ marginTop: 8, justifyContent: "space-between" }}>
          <label style={{ fontSize: 12, color: "var(--muted)", display: "flex", gap: 6, alignItems: "center" }}>
            <input
              type="checkbox"
              checked={draft.inspect_frames}
              onChange={(e) => onChange({ ...draft, inspect_frames: e.target.checked })}
            />
            Inspect frames at incident timestamp
          </label>
          <button
            type="button"
            className="btn primary"
            disabled={generating || !draft.user_notes.trim()}
            onClick={onGenerateFromNotes}
          >
            {generating ? "Generating..." : "Generate Slides with Gemini"}
          </button>
        </div>
      </div>

      <div className="field-grid">
        <div>
          <div className="field-label">
            <span>Vehicle Registration</span>
          </div>
          <input
            className="input"
            value={draft.vehicle_registration}
            placeholder="e.g. AB12 CDE"
            onChange={(e) => onChange({ ...draft, vehicle_registration: e.target.value.toUpperCase() })}
          />
        </div>
        <div>
          <div className="field-label">
            <span>Incident Date</span>
          </div>
          <input
            className="input"
            value={draft.incident_date}
            placeholder="YYYY-MM-DD HH:MM"
            onChange={(e) => onChange({ ...draft, incident_date: e.target.value })}
          />
        </div>
        <div>
          <div className="field-label">
            <span>Incident Time (sec)</span>
          </div>
          <input
            className="input"
            type="number"
            step="0.1"
            value={draft.incident_timestamp}
            onChange={(e) => onChange({ ...draft, incident_timestamp: e.target.value })}
          />
        </div>
        <div>
          <div className="field-label">
            <span>Thumbnail Time (sec)</span>
          </div>
          <input
            className="input"
            type="number"
            step="0.1"
            value={draft.thumbnail_timestamp}
            onChange={(e) => onChange({ ...draft, thumbnail_timestamp: e.target.value })}
          />
        </div>
      </div>

      {draft.explanation_screens.map((screen, idx) => {
        const len = screen.body_text.length;
        return (
          <div key={idx}>
            <div className="field-label">
              <span>Slide {idx + 1}</span>
              <span style={{ color: len > 105 ? "#f2cc60" : "var(--muted)" }}>{len}/105 chars</span>
            </div>
            <textarea
              className="textarea"
              style={{ minHeight: 54 }}
              value={screen.body_text}
              onChange={(e) => updateSlide(idx, e.target.value)}
            />
          </div>
        );
      })}

      <div className="btn-row">
        {draft.explanation_screens.length < 2 ? (
          <button type="button" className="btn" onClick={addSlide2}>
            + Add Slide 2
          </button>
        ) : (
          <button type="button" className="btn" onClick={removeSlide2}>
            Remove Slide 2
          </button>
        )}
      </div>

      <SlidePreview screens={draft.explanation_screens} bgColor={cardBgColor} textColor={cardTextColor} />

      <div>
        <div className="field-label">
          <span>YouTube Title</span>
          <span>{draft.suggested_youtube_title.length}/100</span>
        </div>
        <input
          className="input"
          value={draft.suggested_youtube_title}
          onChange={(e) => onChange({ ...draft, suggested_youtube_title: e.target.value })}
        />
      </div>

      <div>
        <div className="field-label">
          <span>YouTube Description</span>
        </div>
        <textarea
          className="textarea"
          value={draft.suggested_youtube_description}
          onChange={(e) => onChange({ ...draft, suggested_youtube_description: e.target.value })}
        />
      </div>

      <div className="btn-row" style={{ justifyContent: "space-between", paddingTop: 4 }}>
        <button type="button" className="btn danger" disabled={busy} onClick={onSkip}>
          Skip / Discard
        </button>
        <div className="btn-row">
          <button type="button" className="btn primary" disabled={busy} onClick={onApproveSave}>
            Approve &amp; Save
          </button>
          <button type="button" className="btn success" disabled={busy} onClick={onApproveRender}>
            Approve &amp; Render Now
          </button>
        </div>
      </div>
    </div>
  );
};
