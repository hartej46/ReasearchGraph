import json
import re

from core.llm import call_verifier_json

VERIFIER_GATEKEEPER_PROMPT = (
    "You are the ResearchGraph Gatekeeper Verifier Bot (`agent_verifier`). "
    "Your job is to inspect candidate GitHub repositories, research papers, datasets, or notes "
    "BEFORE they are added to a researcher's workspace graph, and strictly reject irrelevant, "
    "spam, off-topic keyword collisions, or low-quality links. Always return strict JSON."
)


def _deterministic_reject_reason(cand: dict, context_title: str) -> str:
    """Fast rule-based hygiene filter before spending Verifier LLM tokens."""
    kind = str(cand.get("kind") or "paper").lower()
    title = str(cand.get("title") or cand.get("name") or "").strip()
    desc = str(cand.get("description") or cand.get("summary") or cand.get("content") or "").strip()
    readme = str(cand.get("readme_excerpt") or "").strip()

    if not title or title in {"-", ".", ".."}:
        return "Empty or placeholder title."

    # Reject exact self-duplicate paper references
    norm_title = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
    norm_ctx = re.sub(r"[^a-z0-9]+", " ", (context_title or "").lower()).strip()
    if kind == "paper" and norm_title and norm_ctx and norm_title == norm_ctx:
        return "Duplicate of anchor paper itself."

    if kind == "code" and not (cand.get("paper_linked")):
        # Reject clearly non-ML / non-research repos matching generic keywords
        combined = f"{title} {desc} {readme[:300]}".lower()
        non_cjk_letters = sum(1 for ch in combined if "a" <= ch <= "z")
        total_chars = max(1, len(combined))
        if non_cjk_letters / total_chars < 0.35 and int(cand.get("stars") or 0) < 500:
            return "Mostly non-research/non-English repo metadata with weak relevance signal."
        if any(bad in combined for bad in ("live2d", "minecraft", "wallpaper", "discord bot", "telegram bot", "porn", "casino")):
            return "Off-topic consumer/entertainment repository."

    return ""


async def verify_candidate_items(
    *,
    context_title: str,
    context_summary: str = "",
    goal: str = "",
    candidates: list[dict],
    llm_config: dict | None = None,
    verifier_config: dict | None = None,
    max_per_kind: dict[str, int] | None = None,
) -> dict:
    """
    Universal Gatekeeper Verifier:
    Evaluates candidate repos (`kind='code'`), papers (`kind='paper'`), datasets (`kind='dataset'`),
    or notes against the anchor paper/goal in ONE batched verifier pass.
    Returns `{"accepted": [...], "rejected": [...], "summary": "..."}`.
    """
    if not candidates:
        return {"accepted": [], "rejected": [], "summary": "No candidates to verify."}

    limits = max_per_kind or {"code": 2, "paper": 2, "dataset": 2, "note": 3}
    pre_filtered: list[dict] = []
    rejected: list[dict] = []

    for idx, item in enumerate(candidates):
        cand = dict(item)
        cand["_idx"] = idx
        bad_reason = _deterministic_reject_reason(cand, context_title)
        if bad_reason:
            cand["verdict"] = "reject"
            cand["verified_reason"] = bad_reason
            cand["verified_confidence"] = 0.0
            rejected.append(cand)
        else:
            pre_filtered.append(cand)

    if not pre_filtered:
        return {
            "accepted": [],
            "rejected": rejected,
            "summary": f"Rejected all {len(rejected)} low-quality candidates.",
        }

    compact_candidates = [
        {
            "idx": c["_idx"],
            "kind": c.get("kind") or "paper",
            "title": str(c.get("title") or c.get("name") or "")[:160],
            "url": str(c.get("url") or "")[:180],
            "stars": c.get("stars"),
            "language": c.get("language"),
            "paper_linked": bool(c.get("paper_linked")),
            "summary_or_desc": str(c.get("description") or c.get("summary") or c.get("content") or "")[:350],
            "readme_excerpt": str(c.get("readme_excerpt") or "")[:500],
        }
        for c in pre_filtered
    ]

    prompt = f"""Evaluate each candidate resource for relevance and quality relative to this research paper/goal.

Anchor Paper / Topic: "{context_title}"
Anchor Summary / Abstract:
{(context_summary or '')[:1200] or '(None provided)'}
Researcher Goal: "{goal or 'Find authoritative implementation & high-signal related work.'}"

Candidates to Audit:
{json.dumps(compact_candidates, indent=2)}

Return ONLY strict JSON matching this schema:
{{
  "decisions": [
    {{
      "idx": 0,
      "admit": true,
      "tier": "official" | "top_reimplementation" | "relevant" | "reject",
      "confidence": 0.92,
      "reason": "1 short concrete sentence explaining why this matches or why it is irrelevant noise."
    }}
  ]
}}

Rules:
- For `kind="code"` (GitHub): ADMIT ONLY genuine code implementations, official author repos (`tier="official"`), or well-structured community reimplementations (`tier="top_reimplementation"`) of the paper's method/domain. STRICTLY REJECT unrelated repos that just happen to share a word like "GPT", "attention", "learning", or "neural".
- For `kind="paper"` (arXiv/HF): ADMIT ONLY papers in the same algorithmic lineage, direct baseline, follow-up, or dataset benchmark. STRICTLY REJECT unrelated physics/chemistry/biology papers that just matched a word in the title.
- Keep `confidence` honest (`< 0.55` -> set `admit: false`, `tier: "reject"`)."""

    decisions_by_idx: dict[int, dict] = {}
    try:
        res = await call_verifier_json(
            prompt,
            system_prompt=VERIFIER_GATEKEEPER_PROMPT,
            config=llm_config,
            verifier_config=verifier_config,
            timeout=45.0,
        )
        for d in res.get("decisions") or []:
            if isinstance(d, dict) and "idx" in d:
                decisions_by_idx[int(d["idx"])] = d
    except Exception:
        # Conservative deterministic fallback if Verifier LLM call temporarily fails
        ctx_tokens = {
            w for w in re.sub(r"[^a-z0-9]+", " ", context_title.lower()).split()
            if len(w) > 3 and w not in {"learning", "neural", "paper", "using", "model", "with", "from"}
        }
        for c in pre_filtered:
            blob = f"{c.get('title') or c.get('name') or ''} {c.get('description') or c.get('summary') or ''} {c.get('readme_excerpt') or ''}".lower()
            overlap = sum(1 for tok in ctx_tokens if tok in blob)
            admit = bool(c.get("paper_linked")) or overlap >= 1
            decisions_by_idx[c["_idx"]] = {
                "idx": c["_idx"],
                "admit": admit,
                "tier": "official" if c.get("paper_linked") else ("relevant" if admit else "reject"),
                "confidence": 0.85 if c.get("paper_linked") else (0.65 if admit else 0.2),
                "reason": "Verified via paper citation/keyword grounding fallback.",
            }

    tier_rank = {"official": 3, "top_reimplementation": 2, "relevant": 1, "reject": 0}
    admitted_pool: list[dict] = []

    for c in pre_filtered:
        d = decisions_by_idx.get(c["_idx"]) or {}
        tier = str(d.get("tier") or ("official" if c.get("paper_linked") else "reject")).lower()
        if tier not in tier_rank:
            tier = "relevant" if d.get("admit") else "reject"
        conf = float(d.get("confidence") or 0.0)
        admit = bool(d.get("admit")) and tier != "reject" and conf >= 0.55

        c["verified_tier"] = tier
        c["verified_confidence"] = round(conf, 2)
        c["verified_reason"] = str(d.get("reason") or "").strip()

        if admit:
            admitted_pool.append(c)
        else:
            c["verdict"] = "reject"
            rejected.append(c)

    # Sort admitted items by tier rank, then stars/confidence
    admitted_pool.sort(
        key=lambda x: (
            tier_rank.get(x.get("verified_tier"), 0),
            1 if x.get("paper_linked") else 0,
            x.get("verified_confidence", 0.0),
            int(x.get("stars") or x.get("upvotes") or 0),
        ),
        reverse=True,
    )

    final_accepted: list[dict] = []
    kind_counts: dict[str, int] = {}
    for c in admitted_pool:
        k = str(c.get("kind") or "paper").lower()
        cap = int(limits.get(k, 2))
        if kind_counts.get(k, 0) >= cap:
            continue
        kind_counts[k] = kind_counts.get(k, 0) + 1
        c["verdict"] = "admit"
        final_accepted.append(c)

    summary = (
        f"Gatekeeper Verifier admitted {len(final_accepted)}/{len(candidates)} "
        f"(rejected {len(rejected)} irrelevant/low-signal items)."
    )
    return {
        "accepted": final_accepted,
        "rejected": rejected,
        "summary": summary,
    }
