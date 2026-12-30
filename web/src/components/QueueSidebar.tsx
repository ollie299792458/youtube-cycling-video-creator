import React from "react";
import type { ClipSummary } from "../types";

interface QueueSidebarProps {
  items: ClipSummary[];
  selectedId: string | null;
  statusFilter: string;
  searchQuery: string;
  onStatusFilterChange: (status: string) => void;
  onSearchChange: (query: string) => void;
  onSelect: (clipId: string) => void;
}

const FILTERS: Array<{ key: string; label: string }> = [
  { key: "needs_review", label: "Needs Review" },
  { key: "auto_approved", label: "Auto-Approved" },
  { key: "approved", label: "Approved" },
  { key: "rendered", label: "Rendered" },
  { key: "skipped", label: "Skipped" },
  { key: "all", label: "All" },
];

export const QueueSidebar: React.FC<QueueSidebarProps> = ({
  items,
  selectedId,
  statusFilter,
  searchQuery,
  onStatusFilterChange,
  onSearchChange,
  onSelect,
}) => {
  const q = searchQuery.trim().toLowerCase();
  const filtered = items.filter((item) => {
    if (!q) return true;
    return (
      item.clip_id.toLowerCase().includes(q) ||
      (item.source_video_name || "").toLowerCase().includes(q) ||
      (item.suggested_youtube_title || "").toLowerCase().includes(q) ||
      (item.vehicle_registration || "").toLowerCase().includes(q)
    );
  });

  return (
    <aside className="sidebar">
      <div className="sidebar-controls">
        <div className="filter-tabs">
          {FILTERS.map((f) => (
            <button
              key={f.key}
              type="button"
              className={`filter-tab ${statusFilter === f.key ? "active" : ""}`}
              onClick={() => onStatusFilterChange(f.key)}
            >
              {f.label}
            </button>
          ))}
        </div>
        <input
          className="search-input"
          type="text"
          placeholder="Filter by filename, plate, title..."
          value={searchQuery}
          onChange={(e) => onSearchChange(e.target.value)}
        />
      </div>

      <div className="queue-list">
        {filtered.length === 0 ? (
          <div className="empty-state" style={{ padding: "24px 12px", fontSize: 13 }}>
            No clips in this filter.
          </div>
        ) : (
          filtered.map((item) => {
            const confPct =
              item.confidence_score != null ? `${Math.round(item.confidence_score * 100)}%` : null;
            const badgeClass =
              item.effective_status === "rendered"
                ? "rendered"
                : item.review_status === "needs_review"
                  ? "needs_review"
                  : item.review_status === "skipped"
                    ? "skipped"
                    : "approved";

            return (
              <button
                key={item.clip_id}
                type="button"
                className={`queue-item ${selectedId === item.clip_id ? "selected" : ""}`}
                onClick={() => onSelect(item.clip_id)}
              >
                <div className="queue-item-top">
                  <span className="queue-item-name" title={item.source_video_name || item.clip_id}>
                    {item.source_video_name || item.clip_id}
                  </span>
                  <span className={`badge ${badgeClass}`}>
                    {item.effective_status === "rendered"
                      ? "Rendered"
                      : confPct
                        ? `${confPct}`
                        : item.review_status}
                  </span>
                </div>
                <div className="queue-item-sub">
                  {item.incident_category ? `${item.incident_category} · ` : ""}
                  {item.vehicle_registration || "No plate"}
                  {item.render_job && (item.render_job.status === "queued" || item.render_job.status === "running")
                    ? ` · ${item.render_job.status}...`
                    : ""}
                </div>
              </button>
            );
          })
        )}
      </div>
    </aside>
  );
};
