import React, { useEffect, useRef, useState } from "react";
import type { CandidateTimestamp } from "../types";

interface VideoPlayerProps {
  clipId: string;
  sourceExists: boolean;
  incidentTimestamp: number | null;
  thumbnailTimestamp: number | null;
  candidates: CandidateTimestamp[];
  onSetIncidentTime: (seconds: number) => void;
  onSetThumbnailTime: (seconds: number) => void;
  onReadPlateAtTime: (seconds: number) => void;
  readingPlate: boolean;
}

function fmtTime(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = (sec % 60).toFixed(1).padStart(4, "0");
  return `${m}:${s}`;
}

export const VideoPlayer: React.FC<VideoPlayerProps> = ({
  clipId,
  sourceExists,
  incidentTimestamp,
  thumbnailTimestamp,
  candidates,
  onSetIncidentTime,
  onSetThumbnailTime,
  onReadPlateAtTime,
  readingPlate,
}) => {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [currentTime, setCurrentTime] = useState(0);

  const jumpTo = (seconds: number) => {
    const el = videoRef.current;
    if (!el) return;
    el.currentTime = Math.max(0, seconds);
    setCurrentTime(el.currentTime);
  };

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      const el = videoRef.current;
      if (!el) return;

      if (e.code === "Space") {
        e.preventDefault();
        if (el.paused) el.play();
        else el.pause();
      } else if (e.key === "j" || e.key === "J") {
        jumpTo(el.currentTime - 5);
      } else if (e.key === "l" || e.key === "L") {
        jumpTo(el.currentTime + 5);
      } else if (e.key === ",") {
        jumpTo(el.currentTime - 0.2);
      } else if (e.key === ".") {
        jumpTo(el.currentTime + 0.2);
      } else if (e.key === "i" || e.key === "I") {
        onSetIncidentTime(Number(el.currentTime.toFixed(1)));
      } else if (e.key === "t" || e.key === "T") {
        onSetThumbnailTime(Number(el.currentTime.toFixed(1)));
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onSetIncidentTime, onSetThumbnailTime]);

  if (!sourceExists) {
    return (
      <div className="card">
        <div className="banner error">Source video file not found on disk for {clipId}.</div>
      </div>
    );
  }

  return (
    <div className="card">
      <video
        ref={videoRef}
        key={clipId}
        className="video-el"
        controls
        preload="metadata"
        src={`/api/items/${encodeURIComponent(clipId)}/video`}
        onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
      />

      <div className="btn-row" style={{ justifyContent: "space-between" }}>
        <span style={{ fontSize: 12, color: "var(--muted)" }}>
          Playhead: <strong>{fmtTime(currentTime)}</strong> ({currentTime.toFixed(1)}s)
        </span>
        <div className="btn-row">
          <button
            type="button"
            className="btn primary"
            onClick={() => onSetIncidentTime(Number(currentTime.toFixed(1)))}
            title="Shortcut: I"
          >
            Set Incident (I)
          </button>
          <button
            type="button"
            className="btn"
            onClick={() => onSetThumbnailTime(Number(currentTime.toFixed(1)))}
            title="Shortcut: T"
          >
            Set Thumbnail (T)
          </button>
          <button
            type="button"
            className="btn"
            disabled={readingPlate}
            onClick={() => onReadPlateAtTime(Number(currentTime.toFixed(1)))}
          >
            {readingPlate ? "Reading Plate..." : "Read Plate Here"}
          </button>
        </div>
      </div>

      <div className="btn-row">
        {incidentTimestamp != null && (
          <button type="button" className="btn" onClick={() => jumpTo(Math.max(0, incidentTimestamp - 3))}>
            Jump Incident ({fmtTime(incidentTimestamp)})
          </button>
        )}
        {thumbnailTimestamp != null && (
          <button type="button" className="btn" onClick={() => jumpTo(thumbnailTimestamp)}>
            Jump Thumb ({fmtTime(thumbnailTimestamp)})
          </button>
        )}
        {candidates.map((c, idx) => (
          <button
            key={`${c.start_seconds}-${idx}`}
            type="button"
            className="btn"
            onClick={() => jumpTo(c.start_seconds)}
            title={c.description}
          >
            Candidate {idx + 1} ({fmtTime(c.start_seconds)})
          </button>
        ))}
      </div>

      <div style={{ fontSize: 11, color: "var(--muted)" }}>
        Shortcuts: Space = Play/Pause · J/L = ±5s · ,/. = ±0.2s · I = Set Incident · T = Set Thumbnail
      </div>
    </div>
  );
};
