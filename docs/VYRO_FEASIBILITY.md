# Vyro Platform Feasibility & Capability Matrix (Phase 1)

## 1. Platform & Legal Verification (Beast GCP, LLC — `vyro.com`)
- **Creator Eligibility & India Availability:** Creators must be 18+ with public social accounts in good standing. Vyro operates for creators in India, with geographic location determining campaign eligibility. **TikTok is banned in India**, so Indian creators are automatically routed to **YouTube Shorts**, **Instagram Reels (Professional/Business account required)**, and **X**.
- **Campaign Mechanics:**
  - **Standard Clipping Campaigns:** Produce short vertical clips from brief-permitted source footage, publish to connected social account, submit live URL, and **preserve the source/edited file** upon request.
  - **Collab Campaigns:** Require pre-posting review/approval before live publication.
  - **Minimum Views:** Typically **5,000 verified views per individual post** (not cumulative across posts), with per-post payout caps (often up to $1,000) and posting frequency caps (typically **5 posts per account per campaign per 24 hours**).
- **Payouts & Withdrawals (India):** Processed via **Whop** (requires KYC + linked local bank account or PayPal where supported). Minimum withdrawal **$10 USD**, once every **7 days** (USD→INR conversion/FX fees may apply).
- **API & Terms Restrictions:** Vyro connects to creator social accounts via official social platform APIs, but **does not provide a public creator API** for campaign scraping or automated bot submissions. Unauthorized scraping, data mining, bot submissions, artificial view boosting, reposting duplicates, and missing FTC disclosures (`#ad`/`#sponsored`) are strictly prohibited.

## 2. Capability Matrix

### Category A — Fully Automatable (Local & Supported Methods)
1. **Brief Parsing & Opportunity Scoring** (`src/vyro/intelligence.py`) — Evaluates CPM, remaining budget, deadline, min views, production effort, source footage, viable clips, India compatibility, and expected earnings/hour.
2. **Clip Discovery, Transcription, Editing & Rendering** (`src/vyro/producer.py`) — Reuses `VideoDownloader`, `HeatmapExtractor`, `AudioLoudnessScanner`, `Transcriber`, `HighlightDetector`, `SubtitleGenerator`, and `VideoRenderer` with campaign-specific rules and source file preservation under `output/vyro/<campaign_id>/`.
3. **Compliance & Disclosure Engine** (`src/vyro/compliance.py`) — Verifies source permissions, FTC disclosures, personal-branding isolation, restricted claims, duration, 24h posting cap, and license flags; pauses unclear/high-risk clips in `PAUSED_APPROVAL`.
4. **Resource-Aware Scheduling & Crash Recovery** (`src/vyro/pipeline.py` + `DailyMissionController`) — Persistent 17-state SQLite machine (`logs/vyro_pipeline.db`), exponential-backoff retries, duplicate `file_hash` prevention, and personal-channel daily-goal protection.
5. **Performance Normalization & Shared Learning** (`src/vyro/learning.py`) — Tracks approval rates, earnings per production hour, hooks, durations, and platforms separately from personal channel analytics.

### Category B — Automatable After Initial Account Authorization or User Approval
1. **Campaign Feed Discovery** (`src/vyro/discovery.py`) — Authorized feed URL (`VYRO_FEED_URL`) or assisted JSON/brief import (`logs/vyro_campaign_inbox.json` or dashboard import) + snapshot diffing.
2. **Campaign Participation & Unusual License Acceptance** — Requires explicit user authorization (`/api/vyro/campaigns/{id}/authorize`), especially when perpetual/irrevocable license terms are detected.
3. **Social Account Publishing** (`src/vyro/publisher.py`) — Dedicated isolated Vyro OAuth tokens (YouTube Data API v3) or assisted publish handoff for IG Reels / X.
4. **Vyro Submission & Review Confirmation** — Assisted submission handoff recording verified submission IDs; never assumes `SUBMITTED` without confirmation.

### Category C — Must Remain Manual
1. **Vyro & Whop Account Creation + KYC Verification**
2. **Binding Legal Terms & Payout/Withdrawal Initiation** (`record_payout` enforces `authorized_by_user=True`)
3. **TikTok Publishing from India** (automatically excluded by `get_platform_compatibility(..., region="IN")`)
