import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchItemDetail,
  fetchItems,
  fetchJobs,
  fetchUiConfig,
  generateCopyFromNotes,
  readPlateAtTimestamp,
  renderItem,
  saveItem,
  triggerScanUnreported,
} from "./api";
import { QueueSidebar } from "./components/QueueSidebar";
import { ReviewForm, type ReviewDraft } from "./components/ReviewForm";
import { VideoPlayer } from "./components/VideoPlayer";
import type { ClipDetail, ClipSummary, RenderJob, UiConfig } from "./types";

function detailToDraft(detail: ClipDetail): ReviewDraft {
  const m = detail.metadata;
  return {
    user_notes: m.inference?.user_notes || "",
    vehicle_registration: m.vehicle_registration || "",
    incident_date: m.incident_date || "",
    incident_timestamp:
      m.incident_timestamp != null
        ? String(m.incident_timestamp)
        : m.incident_timestamp_seconds != null
          ? String(m.incident_timestamp_seconds)
          : "",
    thumbnail_timestamp: m.thumbnail_timestamp != null ? String(m.thumbnail_timestamp) : "",
    explanation_screens:
      m.explanation_screens && m.explanation_screens.length > 0
        ? m.explanation_screens
        : [{ heading: "", body_text: "" }],
    suggested_youtube_title: m.suggested_youtube_title || "",
    suggested_youtube_description: m.suggested_youtube_description || "",
    inspect_frames: true,
  };
}

export default function App() {
  const [allItems, setAllItems] = useState<ClipSummary[]>([]);
  const [statusFilter, setStatusFilter] = useState<string>("needs_review");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ClipDetail | null>(null);
  const [draft, setDraft] = useState<ReviewDraft | null>(null);
  const [jobs, setJobs] = useState<RenderJob[]>([]);
  const [uiConfig, setUiConfig] = useState<UiConfig>({
    card_background_color: "#1e293b",
    card_text_color: "#FFFFFF",
  });
  const [busy, setBusy] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [readingPlate, setReadingPlate] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const hadActiveJobsRef = useRef(false);

  const loadQueue = useCallback(async (preferredId?: string | null) => {
    try {
      const items = await fetchItems("all");
      setAllItems(items);
      const hasNeedsReview = items.some((i) => i.review_status === "needs_review");
      if (!hasNeedsReview && items.length > 0) {
        setStatusFilter((prev) => (prev === "needs_review" ? "all" : prev));
      }
      if (preferredId && items.some((i) => i.clip_id === preferredId)) {
        setSelectedId(preferredId);
      } else {
        setSelectedId((prev) => {
          if (prev && items.some((i) => i.clip_id === prev)) return prev;
          const firstReview = items.find((i) => i.review_status === "needs_review");
          return firstReview ? firstReview.clip_id : items[0]?.clip_id ?? null;
        });
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to load queue");
    }
  }, []);

  useEffect(() => {
    void loadQueue();
    void fetchUiConfig()
      .then((cfg) => setUiConfig(cfg))
      .catch(() => {});
  }, [loadQueue]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      setDraft(null);
      return;
    }
    setStatusMsg(null);
    setErrorMsg(null);
    void fetchItemDetail(selectedId)
      .then((d) => {
        setDetail(d);
        setDraft(detailToDraft(d));
      })
      .catch((err) => {
        setErrorMsg(err instanceof Error ? err.message : "Failed to load clip details");
      });
  }, [selectedId]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      void fetchJobs()
        .then((j) => {
          setJobs(j);
          const hasActive = j.some((job) => job.status === "queued" || job.status === "running");
          if (hadActiveJobsRef.current && !hasActive) {
            void fetchItems("all").then(setAllItems).catch(() => {});
          }
          hadActiveJobsRef.current = hasActive;
        })
        .catch(() => {});
    }, 2500);
    return () => window.clearInterval(timer);
  }, []);

  const filteredItems = allItems.filter((item) => {
    if (statusFilter === "all") return true;
    if (statusFilter === "rendered") return item.completed_exists;
    return item.review_status === statusFilter;
  });

  const advanceToNext = (currentId: string, itemsSnapshot: ClipSummary[]) => {
    const remaining = itemsSnapshot.filter(
      (i) => i.clip_id !== currentId && i.review_status === "needs_review"
    );
    if (remaining.length > 0) {
      setSelectedId(remaining[0].clip_id);
    }
  };

  const buildPayload = (reviewStatus: "approved" | "skipped") => {
    if (!draft) return {};
    return {
      review_status: reviewStatus,
      user_notes: draft.user_notes || null,
      vehicle_registration: draft.vehicle_registration || null,
      incident_date: draft.incident_date || null,
      incident_timestamp: draft.incident_timestamp ? Number(draft.incident_timestamp) : null,
      thumbnail_timestamp: draft.thumbnail_timestamp ? Number(draft.thumbnail_timestamp) : null,
      explanation_screens: draft.explanation_screens,
      suggested_youtube_title: draft.suggested_youtube_title,
      suggested_youtube_description: draft.suggested_youtube_description,
    };
  };

  const handleApproveSave = async () => {
    if (!detail || !draft) return;
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await saveItem(detail.clip_id, buildPayload("approved"));
      setStatusMsg("Approved & saved (backed up to review state JSON).");
      const updated = await fetchItems("all");
      setAllItems(updated);
      advanceToNext(detail.clip_id, updated);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Save failed");
    } finally {
      setBusy(false);
    }
  };

  const handleApproveRender = async () => {
    if (!detail || !draft) return;
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const job = await renderItem(detail.clip_id, buildPayload("approved"));
      setStatusMsg(`Queued render job ${job.job_id}.`);
      const updated = await fetchItems("all");
      setAllItems(updated);
      advanceToNext(detail.clip_id, updated);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Render failed");
    } finally {
      setBusy(false);
    }
  };

  const handleSkip = async () => {
    if (!detail || !draft) return;
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await saveItem(detail.clip_id, buildPayload("skipped"));
      setStatusMsg("Marked skipped.");
      const updated = await fetchItems("all");
      setAllItems(updated);
      advanceToNext(detail.clip_id, updated);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Skip failed");
    } finally {
      setBusy(false);
    }
  };

  const handleGenerate = async () => {
    if (!detail || !draft) return;
    setGenerating(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await generateCopyFromNotes(detail.clip_id, {
        user_notes: draft.user_notes,
        vehicle_registration: draft.vehicle_registration || null,
        incident_date: draft.incident_date || null,
        incident_timestamp: draft.incident_timestamp ? Number(draft.incident_timestamp) : null,
        inspect_frames: draft.inspect_frames,
      });
      setDraft({
        ...draft,
        vehicle_registration: res.vehicle_registration || draft.vehicle_registration,
        explanation_screens:
          res.explanation_screens && res.explanation_screens.length > 0
            ? res.explanation_screens
            : draft.explanation_screens,
        suggested_youtube_title: res.suggested_youtube_title || draft.suggested_youtube_title,
        suggested_youtube_description:
          res.suggested_youtube_description || draft.suggested_youtube_description,
      });
      setStatusMsg("Generated new slides and YouTube copy from your notes.");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Generation failed");
    } finally {
      setGenerating(false);
    }
  };

  const handleReadPlate = async (sec: number) => {
    if (!detail || !draft) return;
    setReadingPlate(true);
    setErrorMsg(null);
    try {
      const res = await readPlateAtTimestamp(detail.clip_id, sec);
      if (res.plate_readable && res.vehicle_registration) {
        setDraft({ ...draft, vehicle_registration: res.vehicle_registration });
        setStatusMsg(`Detected plate: ${res.vehicle_registration} (${res.notes})`);
      } else {
        setStatusMsg(`Plate not clearly readable at ${sec.toFixed(1)}s: ${res.notes}`);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Plate check failed");
    } finally {
      setReadingPlate(false);
    }
  };

  const handleScanUnreported = async () => {
    setErrorMsg(null);
    try {
      const job = await triggerScanUnreported(false);
      setStatusMsg(`Started unreported video scan (job ${job.job_id}).`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Scan failed");
    }
  };

  const needsReviewCount = allItems.filter((i) => i.review_status === "needs_review").length;
  const approvedCount = allItems.filter((i) => i.review_status === "approved").length;
  const renderedCount = allItems.filter((i) => i.completed_exists).length;
  const activeJobs = jobs.filter((j) => j.status === "queued" || j.status === "running");

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-title">
          <span>Cycling Video Review</span>
        </div>
        <div className="topbar-stats">
          <span className="stat-pill warn">Needs Review: {needsReviewCount}</span>
          <span className="stat-pill ok">Approved: {approvedCount}</span>
          <span className="stat-pill">Rendered: {renderedCount}</span>
          {activeJobs.length > 0 && (
            <span className="stat-pill warn">Active Jobs: {activeJobs.length}</span>
          )}
          <button type="button" className="btn" onClick={handleScanUnreported}>
            Scan Unreported Clips
          </button>
        </div>
      </header>

      <div className="workspace">
        <QueueSidebar
          items={filteredItems}
          selectedId={selectedId}
          statusFilter={statusFilter}
          searchQuery={searchQuery}
          onStatusFilterChange={setStatusFilter}
          onSearchChange={setSearchQuery}
          onSelect={setSelectedId}
        />

        {detail && draft ? (
          <main className="main-pane">
            <VideoPlayer
              clipId={detail.clip_id}
              sourceExists={detail.source_video_exists}
              incidentTimestamp={
                draft.incident_timestamp ? Number(draft.incident_timestamp) : null
              }
              thumbnailTimestamp={
                draft.thumbnail_timestamp ? Number(draft.thumbnail_timestamp) : null
              }
              candidates={detail.metadata.inference?.candidate_timestamps || []}
              onSetIncidentTime={(sec) =>
                setDraft((prev) => (prev ? { ...prev, incident_timestamp: String(sec) } : prev))
              }
              onSetThumbnailTime={(sec) =>
                setDraft((prev) => (prev ? { ...prev, thumbnail_timestamp: String(sec) } : prev))
              }
              onReadPlateAtTime={handleReadPlate}
              readingPlate={readingPlate}
            />

            <ReviewForm
              detail={detail}
              draft={draft}
              cardBgColor={uiConfig.card_background_color}
              cardTextColor={uiConfig.card_text_color}
              busy={busy}
              generating={generating}
              statusMessage={statusMsg}
              errorMessage={errorMsg}
              onChange={setDraft}
              onGenerateFromNotes={handleGenerate}
              onApproveSave={handleApproveSave}
              onApproveRender={handleApproveRender}
              onSkip={handleSkip}
            />
          </main>
        ) : (
          <div className="empty-state">
            Select a clip from the sidebar, or click <strong>Scan Unreported Clips</strong> to infer new videos.
          </div>
        )}
      </div>
    </div>
  );
}
