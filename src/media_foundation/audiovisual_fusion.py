"""Audiovisual Fusion Engine (Section 5).

Synchronizes audio/transcript observations with local visual scan observations by
timestamp so candidates are classified honestly as audiovisual_boosted, audio_only,
visual_only, or weak_payoff_risk (reducing false positives).
"""

from typing import Any, Dict, List


class AudiovisualFusionEngine:
    """Combines timestamp-aligned audio & visual evidence into unified candidate insights."""

    def fuse_candidate(
        self,
        *,
        start_sec: float,
        end_sec: float,
        audio_summary: Dict[str, Any],
        visual_scan: Dict[str, Any],
    ) -> Dict[str, Any]:
        s, e = float(start_sec), float(end_sec)
        scenes = [float(t) for t in (visual_scan.get("scenes") or []) if s <= float(t) <= e]
        blacks = [
            b for b in (visual_scan.get("black_frames") or [])
            if float(b.get("end", 0)) >= s and float(b.get("start", 0)) <= e
        ]
        kfs = [
            k for k in (visual_scan.get("keyframes") or [])
            if s <= float(k.get("timestamp_sec", -1)) <= e
        ]

        audio_events = audio_summary.get("events") or []
        audio_strong = bool(audio_events) or float(audio_summary.get("voice_activity_ratio") or 0.0) >= 0.65
        visual_strong = len(scenes) >= 1 or len(kfs) >= 2
        has_black_gap = len(blacks) > 0

        if audio_strong and has_black_gap:
            signal_type = "weak_payoff_risk"
            bonus = -8.0
            interpretation = "Audio sounds engaging, but black/blank frames overlap the candidate window."
        elif audio_strong and visual_strong:
            signal_type = "audiovisual_boosted"
            bonus = 8.0
            interpretation = "Strong audio/speech aligns with active visual/scene transitions."
        elif audio_strong:
            signal_type = "audio_only"
            bonus = 0.0
            interpretation = "Strong speech/audio energy with minimal visual scene change."
        elif visual_strong:
            signal_type = "visual_only"
            bonus = 2.0
            interpretation = "Active visual event/transitions with quieter audio track."
        else:
            signal_type = "low_signal"
            bonus = -5.0
            interpretation = "Neither audio nor visual signals strongly indicate a standout moment."

        return {
            "signal_type": signal_type,
            "score_adjustment": bonus,
            "scenes_in_window": len(scenes),
            "keyframes_in_window": len(kfs),
            "black_frame_overlaps": len(blacks),
            "interpretation": interpretation,
        }

    def benchmark_audio_vs_audiovisual(self, fused_results: List[Dict[str, Any]]) -> Dict[str, Any]:
        counts = {
            "audiovisual_boosted": 0,
            "audio_only": 0,
            "visual_only": 0,
            "weak_payoff_risk": 0,
            "low_signal": 0,
        }
        for r in fused_results:
            st = r.get("signal_type", "low_signal")
            counts[st] = counts.get(st, 0) + 1
        return {
            "total_evaluated": len(fused_results),
            "counts": counts,
            "false_positives_flagged": counts["weak_payoff_risk"] + counts["low_signal"],
        }
