"""Data models for cycling incident reports and video generation."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

try:
    from pydantic import BaseModel, Field
    HAS_PYDANTIC = True
except ImportError:
    HAS_PYDANTIC = False
    BaseModel = object  # type: ignore

if HAS_PYDANTIC:
    class ExplanationScreen(BaseModel):
        heading: str = Field(
            default="",
            description="Optional short label (leave empty '' for clean centered slides)."
        )
        body_text: str = Field(
            description="Short, snappy 1-sentence slide copy (~10-18 words, max ~100 chars) in a dry conversational UK cycling tone. Include license plate on one slide; no other identifiers and no claimed police outcome."
        )

    class CandidateTimestamp(BaseModel):
        start_seconds: float = Field(description="Timestamp in seconds where this candidate moment begins.")
        peak_seconds: float = Field(description="Timestamp in seconds with the clearest view of this candidate moment.")
        description: str = Field(default="", description="Brief description of what happens at this timestamp.")

    class VideoInferenceMeta(BaseModel):
        confidence_score: float = Field(default=0.0, description="Model confidence from 0.0 to 1.0.")
        confidence_level: str = Field(default="low", description="Confidence level: high, medium, or low.")
        incident_category: str = Field(default="unclear", description="Inferred incident category.")
        inferred_summary: str = Field(default="", description="Short summary of why the clip appears to have been saved.")
        uncertainty_reasons: List[str] = Field(
            default_factory=list,
            description="Reasons the model is unsure (e.g. plate unreadable, multiple candidate moments)."
        )
        candidate_timestamps: List[CandidateTimestamp] = Field(
            default_factory=list,
            description="Alternate candidate timestamps if multiple or ambiguous moments exist."
        )
        user_notes: Optional[str] = Field(
            default=None,
            description="Optional human-entered notes explaining what happened in the clip."
        )
        plate_verified_high_res: bool = Field(
            default=False,
            description="Whether the number plate was verified via high-resolution frame inspection."
        )
        analysis_model: Optional[str] = Field(
            default=None,
            description="Gemini model used to analyze the video."
        )

    class IncidentReportData(BaseModel):
        report_reference: str = Field(description="Police report reference number or unique ID.")
        incident_date: Optional[str] = Field(default=None, description="Date and time of the incident.")
        location: Optional[str] = Field(default=None, description="Road name, town, or junction of incident.")
        vehicle_registration: Optional[str] = Field(default=None, description="Number plate of offending vehicle.")
        vehicle_details: Optional[str] = Field(default=None, description="Make, model, colour of offending vehicle.")
        video_filenames: List[str] = Field(
            default_factory=list,
            description="Video filenames mentioned in the report (e.g. DJI_0012.MP4, GOPRO0123.MP4)."
        )
        incident_timestamp_seconds: Optional[float] = Field(
            default=None,
            description="Timestamp in seconds within the clip where the incident occurs (e.g. 90.0). None if not stated."
        )
        explanation_screens: List[ExplanationScreen] = Field(
            default_factory=list,
            description="1 or 2 full-screen text cards explaining the incident and the driver's infraction."
        )
        suggested_youtube_title: str = Field(
            default="",
            description="Factual, engaging YouTube title."
        )
        suggested_youtube_description: str = Field(
            default="",
            description="YouTube description summarizing the incident and outcome."
        )
        source_type: str = Field(
            default="police_report",
            description="Origin of this metadata: police_report, inferred_video, or manual_review."
        )
        review_status: str = Field(
            default="not_required",
            description="Review workflow status: not_required, auto_approved, needs_review, approved, or skipped."
        )
        inference: Optional[VideoInferenceMeta] = Field(
            default=None,
            description="Multimodal video inference metadata when source_type is inferred_video or manual_review."
        )

        def to_dict(self) -> Dict[str, Any]:
            return self.model_dump()

else:
    # Lightweight fallback for environments where pydantic is not yet installed
    class ExplanationScreen:
        def __init__(self, heading: str = "", body_text: str = ""):
            self.heading = heading
            self.body_text = body_text

        def to_dict(self) -> Dict[str, Any]:
            return {"heading": self.heading, "body_text": self.body_text}

        def model_dump(self) -> Dict[str, Any]:
            return self.to_dict()

        @classmethod
        def model_validate(cls, data: Dict[str, Any]) -> "ExplanationScreen":
            if isinstance(data, cls):
                return data
            return cls(heading=data.get("heading", ""), body_text=data.get("body_text", ""))

    class CandidateTimestamp:
        def __init__(self, start_seconds: float = 0.0, peak_seconds: float = 0.0, description: str = ""):
            self.start_seconds = start_seconds
            self.peak_seconds = peak_seconds
            self.description = description

        def to_dict(self) -> Dict[str, Any]:
            return {
                "start_seconds": self.start_seconds,
                "peak_seconds": self.peak_seconds,
                "description": self.description,
            }

        def model_dump(self) -> Dict[str, Any]:
            return self.to_dict()

        @classmethod
        def model_validate(cls, data: Dict[str, Any]) -> "CandidateTimestamp":
            if isinstance(data, cls):
                return data
            return cls(
                start_seconds=float(data.get("start_seconds", 0.0)),
                peak_seconds=float(data.get("peak_seconds", 0.0)),
                description=str(data.get("description", "")),
            )

    class VideoInferenceMeta:
        def __init__(
            self,
            confidence_score: float = 0.0,
            confidence_level: str = "low",
            incident_category: str = "unclear",
            inferred_summary: str = "",
            uncertainty_reasons: Optional[List[str]] = None,
            candidate_timestamps: Optional[List[CandidateTimestamp]] = None,
            user_notes: Optional[str] = None,
            plate_verified_high_res: bool = False,
            analysis_model: Optional[str] = None,
        ):
            self.confidence_score = confidence_score
            self.confidence_level = confidence_level
            self.incident_category = incident_category
            self.inferred_summary = inferred_summary
            self.uncertainty_reasons = list(uncertainty_reasons or [])
            self.candidate_timestamps = [
                CandidateTimestamp.model_validate(c) if isinstance(c, dict) else c
                for c in (candidate_timestamps or [])
            ]
            self.user_notes = user_notes
            self.plate_verified_high_res = plate_verified_high_res
            self.analysis_model = analysis_model

        def to_dict(self) -> Dict[str, Any]:
            return {
                "confidence_score": self.confidence_score,
                "confidence_level": self.confidence_level,
                "incident_category": self.incident_category,
                "inferred_summary": self.inferred_summary,
                "uncertainty_reasons": self.uncertainty_reasons,
                "candidate_timestamps": [
                    c.to_dict() if hasattr(c, "to_dict") else dict(c)
                    for c in self.candidate_timestamps
                ],
                "user_notes": self.user_notes,
                "plate_verified_high_res": self.plate_verified_high_res,
                "analysis_model": self.analysis_model,
            }

        def model_dump(self) -> Dict[str, Any]:
            return self.to_dict()

        @classmethod
        def model_validate(cls, data: Dict[str, Any]) -> "VideoInferenceMeta":
            if isinstance(data, cls):
                return data
            return cls(
                confidence_score=float(data.get("confidence_score", 0.0)),
                confidence_level=str(data.get("confidence_level", "low")),
                incident_category=str(data.get("incident_category", "unclear")),
                inferred_summary=str(data.get("inferred_summary", "")),
                uncertainty_reasons=list(data.get("uncertainty_reasons") or []),
                candidate_timestamps=[
                    CandidateTimestamp.model_validate(c)
                    for c in (data.get("candidate_timestamps") or [])
                ],
                user_notes=data.get("user_notes"),
                plate_verified_high_res=bool(data.get("plate_verified_high_res", False)),
                analysis_model=data.get("analysis_model"),
            )

    class IncidentReportData:
        def __init__(
            self,
            report_reference: str = "",
            incident_date: Optional[str] = None,
            location: Optional[str] = None,
            vehicle_registration: Optional[str] = None,
            vehicle_details: Optional[str] = None,
            video_filenames: Optional[List[str]] = None,
            incident_timestamp_seconds: Optional[float] = None,
            explanation_screens: Optional[List[ExplanationScreen]] = None,
            suggested_youtube_title: str = "",
            suggested_youtube_description: str = "",
            source_type: str = "police_report",
            review_status: str = "not_required",
            inference: Optional[VideoInferenceMeta] = None,
        ):
            self.report_reference = report_reference
            self.incident_date = incident_date
            self.location = location
            self.vehicle_registration = vehicle_registration
            self.vehicle_details = vehicle_details
            self.video_filenames = video_filenames or []
            self.incident_timestamp_seconds = incident_timestamp_seconds
            self.explanation_screens = [
                ExplanationScreen.model_validate(s) if isinstance(s, dict) else s
                for s in (explanation_screens or [])
            ]
            self.suggested_youtube_title = suggested_youtube_title
            self.suggested_youtube_description = suggested_youtube_description
            self.source_type = source_type
            self.review_status = review_status
            self.inference = (
                VideoInferenceMeta.model_validate(inference)
                if isinstance(inference, dict)
                else inference
            )

        def to_dict(self) -> Dict[str, Any]:
            screens = [
                s.to_dict() if hasattr(s, "to_dict") else dict(s)
                for s in self.explanation_screens
            ]
            inf = (
                self.inference.to_dict()
                if self.inference is not None and hasattr(self.inference, "to_dict")
                else self.inference
            )
            return {
                "report_reference": self.report_reference,
                "incident_date": self.incident_date,
                "location": self.location,
                "vehicle_registration": self.vehicle_registration,
                "vehicle_details": self.vehicle_details,
                "video_filenames": self.video_filenames,
                "incident_timestamp_seconds": self.incident_timestamp_seconds,
                "explanation_screens": screens,
                "suggested_youtube_title": self.suggested_youtube_title,
                "suggested_youtube_description": self.suggested_youtube_description,
                "source_type": self.source_type,
                "review_status": self.review_status,
                "inference": inf,
            }

        def model_dump(self) -> Dict[str, Any]:
            return self.to_dict()

        @classmethod
        def model_validate(cls, data: Dict[str, Any]) -> "IncidentReportData":
            if isinstance(data, cls):
                return data
            screens = [
                ExplanationScreen.model_validate(s) for s in data.get("explanation_screens", [])
            ]
            raw_inf = data.get("inference")
            inf = VideoInferenceMeta.model_validate(raw_inf) if isinstance(raw_inf, dict) else raw_inf
            return cls(
                report_reference=data.get("report_reference", ""),
                incident_date=data.get("incident_date"),
                location=data.get("location"),
                vehicle_registration=data.get("vehicle_registration"),
                vehicle_details=data.get("vehicle_details"),
                video_filenames=data.get("video_filenames", []),
                incident_timestamp_seconds=data.get("incident_timestamp_seconds"),
                explanation_screens=screens,
                suggested_youtube_title=data.get("suggested_youtube_title", ""),
                suggested_youtube_description=data.get("suggested_youtube_description", ""),
                source_type=data.get("source_type", "police_report"),
                review_status=data.get("review_status", "not_required"),
                inference=inf,
            )

        @classmethod
        def model_validate_json(cls, json_str: str) -> "IncidentReportData":
            data = json.loads(json_str)
            return cls.model_validate(data)

        @classmethod
        def model_json_schema(cls) -> Dict[str, Any]:
            return {
                "type": "object",
                "properties": {
                    "report_reference": {
                        "type": "string",
                        "description": "Police report reference number or unique ID.",
                    },
                    "incident_date": {
                        "type": "string",
                        "description": "Date and time of the incident.",
                    },
                    "location": {
                        "type": "string",
                        "description": "Road name, town, or junction of incident.",
                    },
                    "vehicle_registration": {
                        "type": "string",
                        "description": "Number plate of offending vehicle.",
                    },
                    "vehicle_details": {
                        "type": "string",
                        "description": "Make, model, colour of offending vehicle.",
                    },
                    "video_filenames": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Video filenames mentioned in the report (e.g. DJI_0012.MP4, GOPRO0123.MP4).",
                    },
                    "incident_timestamp_seconds": {
                        "type": "number",
                        "description": "Timestamp in seconds within the clip where the incident occurs (e.g. 90.0).",
                    },
                    "explanation_screens": {
                        "type": "array",
                        "description": "1 or 2 full-screen text cards explaining the incident and the driver's infraction.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "heading": {
                                    "type": "string",
                                    "description": "Short headline for the slide (e.g. 'The Incident', 'What The Driver Did Wrong').",
                                },
                                "body_text": {
                                    "type": "string",
                                    "description": "Clear, concise explanation (2-4 sentences, max ~280 chars) suitable for a full-screen video slide.",
                                },
                            },
                            "required": ["heading", "body_text"],
                        },
                    },
                    "suggested_youtube_title": {
                        "type": "string",
                        "description": "Factual, engaging YouTube title.",
                    },
                    "suggested_youtube_description": {
                        "type": "string",
                        "description": "YouTube description summarizing the incident and outcome.",
                    },
                },
                "required": ["report_reference", "explanation_screens"],
            }
