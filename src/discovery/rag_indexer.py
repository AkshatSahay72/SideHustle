"""Transcript RAG Indexer & Semantic Moment Retrieval (Phase 3).

Builds overlapping sentence-aware transcript chunks with surrounding context,
embeds them via MemoryBrain's local nomic-embed-text (keep_alive=0, lexical
fallback in Eco mode), and retrieves complete semantic moments.
"""

import hashlib
from typing import Any, Dict, List, Optional

from src.core.memory_brain import MemoryBrain, _cosine_similarity, _lexical_similarity
from src.discovery.source_store import SharedDiscoveryDB

DEFAULT_DISCOVERY_PROBES = [
    ("humor_or_joke", "funny joke unexpected punchline laughing hilarious reaction"),
    ("revelation_or_twist", "surprising revelation plot twist shocking truth confession"),
    ("debate_or_opinion", "strong opinion debate disagreement controversial argument"),
    ("emotional_story", "emotional story personal struggle breakthrough inspiring moment"),
    ("insight_or_explanation", "useful explanation unusual fact mind blowing realization conclusion"),
]


class TranscriptRAGIndexer:
    """Indexes full-source transcripts into overlapping RAG chunks for semantic moment search."""

    def __init__(self, store: Optional[SharedDiscoveryDB] = None, memory_brain: Optional[MemoryBrain] = None):
        self.store = store or SharedDiscoveryDB()
        self.mb = memory_brain or MemoryBrain()

    def build_chunks(
        self,
        source_id: str,
        target_window_sec: float = 38.0,
        overlap_sec: float = 12.0,
    ) -> List[Dict[str, Any]]:
        segments = self.store.get_transcript_segments(source_id)
        if not segments:
            return []

        chunks: List[Dict[str, Any]] = []
        n = len(segments)
        i = 0
        while i < n:
            start_t = float(segments[i]["start_sec"])
            texts: List[str] = []
            speakers: List[str] = []
            j = i
            end_t = float(segments[i]["end_sec"])
            while j < n:
                seg_text = (segments[j]["text"] or "").strip()
                if seg_text:
                    texts.append(seg_text)
                sp = (segments[j].get("speaker") or "").strip()
                if sp and sp not in speakers:
                    speakers.append(sp)
                end_t = float(segments[j]["end_sec"])
                if (end_t - start_t) >= target_window_sec and (
                    not seg_text or seg_text[-1] in ".!?"
                ):
                    break
                if (end_t - start_t) >= target_window_sec + 14.0:
                    break
                j += 1

            combined = " ".join(texts).strip()
            if combined:
                ctx_before = " ".join((segments[k]["text"] or "").strip() for k in range(max(0, i - 2), i)).strip()
                ctx_after = " ".join((segments[k]["text"] or "").strip() for k in range(j + 1, min(n, j + 3))).strip()
                cid = "chk_" + hashlib.sha256(f"{source_id}|{start_t:.2f}|{end_t:.2f}".encode()).hexdigest()[:12]
                emb = self.mb._embed_text(combined) or []
                chunks.append(
                    {
                        "chunk_id": cid,
                        "source_id": source_id,
                        "start_sec": round(start_t, 3),
                        "end_sec": round(end_t, 3),
                        "speaker": ", ".join(speakers),
                        "text": combined,
                        "topic": "",
                        "context_before": ctx_before,
                        "context_after": ctx_after,
                        "embedding": emb,
                    }
                )

            if j >= n - 1:
                break
            next_start = max(start_t + 1.0, end_t - overlap_sec)
            while i < n and float(segments[i]["start_sec"]) < next_start:
                i += 1
            if i == j:
                i += 1

        self.store.save_rag_chunks(source_id, chunks)
        return chunks

    @staticmethod
    def _context_completeness_score(text: str) -> float:
        t = (text or "").strip()
        if not t:
            return 0.0
        score = 0.5
        if t[0].isupper() or t[0] in ('"', "'"):
            score += 0.25
        if t[-1] in ".!?\"'":
            score += 0.25
        return min(1.0, score)

    def semantic_search(
        self,
        source_id: str,
        query: str,
        top_k: int = 8,
    ) -> List[Dict[str, Any]]:
        chunks = self.store.get_rag_chunks(source_id)
        if not chunks:
            chunks = self.build_chunks(source_id)
        if not chunks:
            return []

        q_emb = self.mb._embed_text(query)
        scored: List[Dict[str, Any]] = []
        for ch in chunks:
            lex = _lexical_similarity(query, ch["text"])
            cos = _cosine_similarity(q_emb, ch.get("embedding") or []) if (q_emb and ch.get("embedding")) else 0.0
            comp = self._context_completeness_score(ch["text"])
            sim = max(cos, lex) if not (cos and lex) else (0.65 * cos + 0.35 * lex)
            total = 0.75 * sim + 0.25 * comp
            item = dict(ch)
            item["semantic_score"] = round(sim, 4)
            item["completeness_score"] = round(comp, 4)
            item["retrieval_score"] = round(total, 4)
            scored.append(item)

        scored.sort(key=lambda x: x["retrieval_score"], reverse=True)
        return scored[:top_k]

    def discover_interesting_chunks(self, source_id: str, brief_query: str = "", top_k: int = 10) -> List[Dict[str, Any]]:
        probes = list(DEFAULT_DISCOVERY_PROBES)
        if brief_query.strip():
            probes.insert(0, ("campaign_brief_match", brief_query.strip()))

        best_by_chunk: Dict[str, Dict[str, Any]] = {}
        for category, probe_q in probes:
            hits = self.semantic_search(source_id, probe_q, top_k=4)
            for h in hits:
                cid = h["chunk_id"]
                if cid not in best_by_chunk or h["retrieval_score"] > best_by_chunk[cid]["retrieval_score"]:
                    h["matched_category"] = category
                    best_by_chunk[cid] = h

        ranked = sorted(best_by_chunk.values(), key=lambda x: x["retrieval_score"], reverse=True)
        return ranked[:top_k]
