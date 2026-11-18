"""Module: Animated Hormozi-Style ASS Subtitle Generator

Takes word timestamps from faster-whisper for the selected clip interval
and generates an Advanced SubStation Alpha (.ass) file with dynamic
active-word highlighting.
"""

from pathlib import Path
from typing import List, Dict, Any, Optional
from src.utils.logger import logger

def format_ass_time(seconds: float) -> str:
    """Converts seconds into ASS timestamp format: H:MM:SS.cs"""
    hrs = int(seconds // 3600)
    mins = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    centis = int(round((seconds - int(seconds)) * 100))
    if centis >= 100:
        centis = 99
    return f"{hrs}:{mins:02d}:{secs:02d}.{centis:02d}"

class SubtitleGenerator:
    def __init__(
        self,
        font_name: str = "Arial Black",
        font_size: int = 58,
        active_color: str = "&H00FFFF&",  # Bright Yellow in BGR ASS format: &HBBGGRR&
        inactive_color: str = "&HFFFFFF&", # White
        outline_color: str = "&H000000&",  # Black
        outline_width: int = 4,
        words_per_group: int = 4,
    ):
        self.font_name = font_name
        self.font_size = font_size
        self.active_color = active_color
        self.inactive_color = inactive_color
        self.outline_color = outline_color
        self.outline_width = outline_width
        self.words_per_group = words_per_group

    def generate_ass(
        self,
        words: List[Dict[str, Any]],
        clip_start: float,
        clip_end: float,
        output_ass_path: str,
        video_width: int = 1080,
        video_height: int = 1920,
        hook_caption: Optional[str] = None,
    ) -> str:
        """
        Generates Hormozi-style .ass file for words within [clip_start, clip_end].
        Optionally includes an attention-seeking Hook Banner for the first 3.5 seconds.
        Timestamps in ASS will be relative to 00:00:00 (the start of the cut clip).
        """
        out_p = Path(output_ass_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)

        # Filter words within the clip range and shift timestamps relative to clip_start
        clip_words = []
        for w in words:
            w_start = w["start"]
            w_end = w["end"]
            if w_end > clip_start and w_start < clip_end:
                rel_start = max(0.0, w_start - clip_start)
                rel_end = max(rel_start + 0.1, min(clip_end - clip_start, w_end - clip_start))
                clip_words.append({
                    "word": w["word"].upper().strip(),
                    "start": rel_start,
                    "end": rel_end,
                })

        # ASS Header with Styles
        ass_lines = [
            "[Script Info]",
            "ScriptType: v4.00+",
            f"PlayResX: {video_width}",
            f"PlayResY: {video_height}",
            "ScaledBorderAndShadow: yes",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: Hormozi,{self.font_name},{self.font_size},{self.inactive_color},&H000000FF,{self.outline_color},&H80000000,-1,0,0,0,100,100,1,0,1,{self.outline_width},2,2,40,40,780,1",
            f"Style: HookHeader,{self.font_name},50,&H00FFFFFF,&H000000FF,&H00000000,&H90000000,-1,0,0,0,100,100,1,0,1,4,2,8,40,40,240,1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]

        # Add attention-seeking hook header banner for the critical first 3.5 seconds
        if hook_caption and hook_caption.strip():
            clean_hook = hook_caption.strip().upper()
            ass_lines.append(
                f"Dialogue: 1,0:00:00.00,0:00:03.50,HookHeader,,0,0,0,,{{\\c{self.active_color}\\b1}}🔥 {clean_hook} 🔥"
            )

        if not clip_words:
            logger.warning("No words found in clip interval for subtitle generation.")
            out_p.write_text("\n".join(ass_lines), encoding="utf-8")
            return str(out_p.resolve())

        # Group words into short rhythmic chunks
        groups = []
        for i in range(0, len(clip_words), self.words_per_group):
            group = clip_words[i:i + self.words_per_group]
            if group:
                groups.append(group)

        # For each group, create events highlighting the active word
        for group in groups:
            for active_idx, target_word in enumerate(group):
                event_start = format_ass_time(target_word["start"])
                event_end = format_ass_time(target_word["end"])

                # Build dialogue text with active word highlighted
                text_segments = []
                for idx, w in enumerate(group):
                    if idx == active_idx:
                        # Highlight active word with color tag
                        text_segments.append(r"{\c" + self.active_color + r"\fscx110\fscy110}" + w["word"] + r"{\r}")
                    else:
                        text_segments.append(r"{\c" + self.inactive_color + r"}" + w["word"])

                dialogue_text = " ".join(text_segments)
                ass_lines.append(
                    f"Dialogue: 0,{event_start},{event_end},Hormozi,,0,0,0,,{dialogue_text}"
                )

        content = "\n".join(ass_lines)
        out_p.write_text(content, encoding="utf-8")
        logger.info(f"Generated Hormozi ASS subtitles at: {out_p.name} ({len(clip_words)} words)")
        return str(out_p.resolve())
