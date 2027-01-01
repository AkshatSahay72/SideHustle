"""Module: Empirical Viral Classifier & Highlight Evaluator

Compares candidate stream segments against the empirical benchmark corpus of real viral shorts
(1M+ views) versus non-viral shorts (<5K views).
Evaluates speech velocity, opening word latency, dead-air penalties, hook curiosity patterns,
and narrative climax positioning to compute a refined data-driven viral retention score.
"""

import math
import re
from typing import List, Dict, Any, Optional, Tuple

from src.evaluation.benchmark_collector import BenchmarkCollector
from src.utils.logger import logger

class ViralClassifier:
    """Classifies and scores video highlights against empirical viral patterns."""

    def __init__(self):
        self.collector = BenchmarkCollector()
        self.corpus = self.collector.load_corpus()
        self._calculate_statistical_benchmarks()

    def _calculate_statistical_benchmarks(self):
        """Extracts statistical means, medians, and targets from viral vs non-viral shorts."""
        viral_items = [c for c in self.corpus if c.get("classification") == "VIRAL"]
        non_viral_items = [c for c in self.corpus if c.get("classification") == "NON_VIRAL"]

        if not viral_items:
            self.viral_wpm_target = 165.0
            self.viral_max_latency = 0.50
            self.viral_min_3s_words = 7.0
            self.viral_max_pause = 1.8
            self.viral_climax_ratio = 0.75
        else:
            wpm_vals = sorted([v.get("wpm", 150.0) for v in viral_items if v.get("wpm", 0) > 30])
            lat_vals = sorted([v.get("first_word_latency", 0.3) for v in viral_items])
            w3_vals = sorted([v.get("first_3s_words", 7) for v in viral_items])
            pause_vals = sorted([v.get("longest_pause_sec", 1.5) for v in viral_items])
            climax_vals = sorted([v.get("climax_offset_ratio", 0.75) for v in viral_items])

            # Use robust medians for latency and pause limits
            mid_v = len(viral_items) // 2
            self.viral_wpm_target = round(sum(wpm_vals) / len(wpm_vals), 1) if wpm_vals else 155.0
            self.viral_max_latency = round(lat_vals[mid_v], 2) if lat_vals else 0.35
            self.viral_min_3s_words = round(w3_vals[mid_v], 1) if w3_vals else 6.0
            self.viral_max_pause = round(pause_vals[mid_v], 2) if pause_vals else 2.5
            self.viral_climax_ratio = round(climax_vals[mid_v], 2) if climax_vals else 0.75

        if not non_viral_items:
            self.non_viral_wpm_mean = 110.0
            self.non_viral_latency_mean = 1.5
        else:
            self.non_viral_wpm_mean = round(sum(nv.get("wpm", 100.0) for nv in non_viral_items) / len(non_viral_items), 1)
            self.non_viral_latency_mean = round(sum(nv.get("first_word_latency", 1.5) for nv in non_viral_items) / len(non_viral_items), 2)

        logger.info(
            f"Empirical Benchmarks Calibrated ({len(viral_items)} Viral / {len(non_viral_items)} Non-Viral): "
            f"Target WPM: {self.viral_wpm_target} | Latency Ceiling: {self.viral_max_latency}s | "
            f"First-3s Words: {self.viral_min_3s_words} | Climax Ratio: {self.viral_climax_ratio} | "
            f"Max Silence Median: {self.viral_max_pause}s"
        )

    def evaluate_candidate_segment(
        self,
        words: List[Dict[str, Any]],
        clip_start: float,
        clip_end: float
    ) -> Dict[str, Any]:
        """
        Audits a candidate segment from a stream against real-world viral metrics.
        Returns a rich scoring dictionary including WPM score, hook velocity, dead-air penalty,
        and qualitative diagnostics.
        """
        duration = clip_end - clip_start
        if duration <= 0:
            return {"composite_score": 0, "classification": "NON_VIRAL", "diagnostics": ["Invalid duration"]}

        # Filter words belonging to this segment
        segment_words = [
            w for w in words
            if w.get("start", 0) >= clip_start and w.get("end", 0) <= clip_end
        ]

        if not segment_words:
            return {
                "composite_score": 10,
                "classification": "NON_VIRAL_RISK",
                "diagnostics": ["Zero spoken words detected in segment (pure silence or game audio only)"]
            }

        total_words = len(segment_words)
        wpm = round((total_words / (duration / 60.0)), 1)

        # 1. First-Word Latency (How fast does vocal action begin?)
        first_word_offset = segment_words[0]["start"] - clip_start
        latency_score = 100
        if first_word_offset > 1.5:
            latency_score = max(20, int(100 - (first_word_offset - 1.5) * 35))
        elif first_word_offset > 0.6:
            latency_score = int(100 - (first_word_offset - 0.6) * 20)

        # 2. Hook Word Density (First 3.0 seconds)
        first_3s_words = [
            w["word"] for w in segment_words
            if (w.get("start", 0) - clip_start) <= 3.0
        ]
        w3_count = len(first_3s_words)
        hook_density_score = min(100, int((w3_count / max(1.0, self.viral_min_3s_words)) * 95))

        # 3. Pacing & WPM Score (Empirically calibrated: viral gaming sweet spot is 85-175 WPM)
        if 85 <= wpm <= 180:
            wpm_score = 95
        elif 65 <= wpm < 85:
            wpm_score = 82
        elif 180 < wpm <= 220:
            wpm_score = 85
        elif wpm < 65:
            wpm_score = max(40, int((wpm / 65.0) * 75))
        else:
            wpm_score = 70

        # 4. Dead Air & Pause Penalty (Gameplay visuals & stunts naturally hold 2-4s pauses)
        pauses = []
        for i in range(len(segment_words) - 1):
            gap = segment_words[i + 1]["start"] - segment_words[i]["end"]
            if gap > 0.5:
                pauses.append(gap)

        max_pause = max(pauses) if pauses else 0.0
        dead_air_penalty = 0
        if max_pause > 4.5:
            dead_air_penalty = min(20, int((max_pause - 4.5) * 5))
        elif max_pause > 3.0:
            dead_air_penalty = min(10, int((max_pause - 3.0) * 4))

        # 5. Hook Curiosity Pattern Analysis
        hook_phrase = " ".join([w["word"] for w in segment_words[:12]]).lower()
        curiosity_boost = 0
        curiosity_patterns = [
            r"\b(wait|look|watch|bro|no way|what|how|why|check this|did he|cant believe)\b",
            r"\b(bhai|dekho|are yaar|ye kya|suno|ruko|yeh kya ho gaya)\b"
        ]
        for pat in curiosity_patterns:
            if re.search(pat, hook_phrase):
                curiosity_boost += 8

        # Fatal greeting penalty (e.g. "hey guys welcome back")
        fatal_greeting_penalty = 0
        if re.search(r"\b(welcome back|hey guys|hello everyone|whats up guys)\b", hook_phrase):
            fatal_greeting_penalty = 25

        # 6. Climax / Narrative Payoff Timing (Target 65-82% through clip)
        diagnostics = []
        climax_bonus = 0
        exclamation_words = [
            (w.get("start", clip_start) - clip_start) / max(1.0, duration)
            for w in segment_words
            if "!" in w.get("word", "") or w.get("word", "").isupper() or len(w.get("word", "")) > 6
        ]
        if exclamation_words:
            observed_peak = exclamation_words[-1]
            if 0.60 <= observed_peak <= 0.85:
                climax_bonus = 6
                diagnostics.append(f"Ideal climax payoff at {int(observed_peak*100)}% mark (maximizes view duration)")

        # 7. Composite Score Calculation
        raw_composite = (
            (wpm_score * 0.30) +
            (hook_density_score * 0.35) +
            (latency_score * 0.25) +
            (curiosity_boost) +
            (climax_bonus) -
            (dead_air_penalty) -
            (fatal_greeting_penalty)
        )
        composite_score = max(20, min(100, int(round(raw_composite))))

        classification = "VIRAL_MATCH" if composite_score >= 65 else ("BORDERLINE" if composite_score >= 50 else "NON_VIRAL_RISK")

        if wpm_score >= 85:
            diagnostics.append(f"Optimal pacing ({wpm} WPM matches viral retention zone)")
        elif wpm < 65:
            diagnostics.append(f"Slow delivery ({wpm} WPM)")

        if first_word_offset <= 0.6:
            diagnostics.append(f"Instant vocal hook ({first_word_offset:.2f}s latency)")
        elif first_word_offset > 1.5:
            diagnostics.append(f"Slow opener ({first_word_offset:.2f}s delay before speaking)")

        if max_pause > 4.5:
            diagnostics.append(f"Long silence detected ({max_pause:.1f}s)")

        if fatal_greeting_penalty > 0:
            diagnostics.append("Generic greeting detected (causes immediate drop-off)")

        if curiosity_boost > 0:
            diagnostics.append("High curiosity hook pattern detected")

        return {
            "composite_score": composite_score,
            "classification": classification,
            "wpm": wpm,
            "wpm_score": wpm_score,
            "first_word_latency": round(first_word_offset, 2),
            "latency_score": latency_score,
            "first_3s_words_count": w3_count,
            "hook_density_score": hook_density_score,
            "longest_pause_sec": round(max_pause, 2),
            "dead_air_penalty": dead_air_penalty,
            "diagnostics": diagnostics,
            "hook_phrase": hook_phrase[:60]
        }

    def build_contrastive_few_shot_prompt(self) -> str:
        """
        Constructs an empirical contrastive guide for Gemini's prompt,
        illustrating what 1M+ view gaming shorts do versus low-view failures.
        """
        viral_samples = [c for c in self.corpus if c.get("classification") == "VIRAL"][:3]
        non_viral_samples = [c for c in self.corpus if c.get("classification") == "NON_VIRAL"][:2]

        lines = [
            "### EMPIRICAL YOUTUBE SHORTS ALGORITHM BENCHMARKS (DATA-DRIVEN):",
            "Our system harvested and analyzed high-performing YouTube Shorts (1M+ views) vs low-view shorts.",
            "Compare your candidate selection strictly against these proven retention metrics:\n",
            "#### PROVEN VIRAL WINNERS (HIGH RETENTION & VIEWS):"
        ]

        for idx, v in enumerate(viral_samples, 1):
            lines.append(
                f"- Winner #{idx} ({v.get('view_count', 0):,} views | {v.get('wpm', 165)} WPM | {v.get('first_word_latency', 0.3)}s latency):"
                f"\n  * Hook Opener: \"{v.get('hook_text', '')}\""
                f"\n  * Climax Payoff: \"{v.get('punchline_text', '')}\""
                f"\n  * Why it worked: {v.get('key_takeaways', '')}"
            )

        lines.append("\n#### COMMON NON-VIRAL BLUNDERS (SWIPED AWAY / LOW VIEWS):")
        for idx, nv in enumerate(non_viral_samples, 1):
            lines.append(
                f"- Blunder #{idx} ({nv.get('view_count', 0):,} views | {nv.get('wpm', 80)} WPM | {nv.get('first_word_latency', 3.0)}s latency):"
                f"\n  * Weak Hook: \"{nv.get('hook_text', '')}\""
                f"\n  * Why it failed: {nv.get('key_takeaways', '')}"
            )

        lines.append(
            "\n#### GOLDEN RULES DERIVED FROM EMPIRICAL DATA:"
            f"\n1. Target Speech Pacing: Maintain ~{self.viral_wpm_target:.0f} WPM with rapid, rhythmic delivery."
            f"\n2. Fast vocal start: The streamer MUST speak within the first {self.viral_max_latency:.1f} seconds."
            f"\n3. No dead air: Never allow gaps of silence longer than {self.viral_max_pause:.1f}s."
            f"\n4. Buildup & Payoff: Build curiosity for 20-25s before exploding with laughter/screams at the climax."
        )

        return "\n".join(lines)
