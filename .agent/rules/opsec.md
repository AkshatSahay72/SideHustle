# OPSEC & Anonymity Guidelines

1. **Identity Isolation:**
   - Channel Identity: `Aki Sidehustle` (`akisidehustle@gmail.com`).
   - Never reference or leak creator's real identity, location, or private emails.
   - Use dedicated Chrome user data directory: `./chrome_profile/` or isolated profile named `SideHustle`.

2. **File Paths:**
   - Strictly forbidden: hardcoding user folder paths like `C:\Users\aksha\...` or specific user directories in code.
   - Strictly required: relative paths (`./temp`, `./output`, `Path(__file__).resolve().parent...`).

3. **Secrets & Credentials:**
   - No API keys in source code. Use `.env` and load via `python-dotenv`.
   - Never commit `.env` or session cookies to Git.

4. **Web Automation Behavior:**
   - Use Playwright with random human-like delays: `random.uniform(2.5, 6.0)` between interactions.
   - Mask automation flags (`navigator.webdriver`).
   - Respect daily rate limits (3-5 videos/day) and scheduled time slots.
