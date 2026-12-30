import React from "react";
import type { ExplanationScreen } from "../types";

interface SlidePreviewProps {
  screens: ExplanationScreen[];
  bgColor?: string;
  textColor?: string;
}

export const SlidePreview: React.FC<SlidePreviewProps> = ({
  screens,
  bgColor = "#1e293b",
  textColor = "#FFFFFF",
}) => {
  return (
    <div>
      <div className="field-label">
        <span>Live Slide Preview ({bgColor})</span>
      </div>
      <div className="slide-preview-grid">
        {screens.map((s, idx) => (
          <div
            key={idx}
            className="slide-card-preview"
            style={{ background: bgColor, color: textColor }}
          >
            {s.body_text || `Slide ${idx + 1} (empty)`}
          </div>
        ))}
      </div>
    </div>
  );
};
