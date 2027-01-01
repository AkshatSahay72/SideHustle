# SideHustle Telemetry Proxy (Vercel -> MongoDB Atlas)

Write-only 24/7 serverless ingestion endpoint. Clients send **sanitized, opt-in** metrics via `POST /api/telemetry` — **no `MONGODB_URI` or `.env` is ever needed on client machines.**

## 1. MongoDB Atlas Setup (Free M0)
1. Create a free cluster at https://cloud.mongodb.com.
2. **Database Access** -> add user `telemetry_writer` with `readWrite` **only** on `sidehustle_telemetry`.
3. **Network Access** -> allow `0.0.0.0/0` (required for Vercel serverless egress IPs).
4. Copy the driver connection string (`mongodb+srv://...`).

## 2. Deploy to Vercel
1. Go to https://vercel.com -> **Add New -> Project** -> import this repo.
2. Set **Root Directory** to **`telemetry_proxy`**.
3. Under **Settings -> Environment Variables**, add:
   - `MONGODB_URI` = your Atlas connection string
   - `MONGODB_DB` = `sidehustle_telemetry`
   - `MONGODB_COLLECTION` = `events`
4. Click **Deploy**. Your endpoint will be:
   `https://<your-project>.vercel.app/api/telemetry`

## 3. Smoke Test (PowerShell)
```powershell
Invoke-RestMethod -Method Post `
  -Uri "https://<your-project>.vercel.app/api/telemetry" `
  -ContentType "application/json" `
  -Body '{"event_id":"test_001","install_id":"inst_demo","telemetry_mode":"DETAILED","metrics":{"content_pillar":"tech","views":100}}'
```
Running the same command twice returns `accepted: 0, duplicates: 1` (idempotent).

## Security Guarantees
- **Write-only (`POST`)** — `GET`, `PUT`, `PATCH`, `DELETE` return `405`.
- **32 KB body limit** (`413`), **max 50 events/batch**, **rate limited** (`429`).
- **Strict allowlist** + rejects any key containing `token`, `secret`, `password`, `cookie`, `email`, `api_key`, `authorization`, `credential`, or `private_key`.
- Zero raw request bodies or secrets logged.
