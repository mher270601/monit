# monit

Automated news monitor: ingests RSS / Telegram channels, classifies (cybersecurity, markets, world),
cross-verifies with search, writes a short post + image card, asks you for approval in Telegram,
then publishes to Telegram, X, Facebook and Instagram.

## Setup
1. Copy `.env.example` to `.env` and fill in keys (a Gemini free key and the Telegram bot are enough to start).
2. Edit `config.yaml` (sources, thresholds, `publish_to`).
3. Local test: `pip install -r requirements.txt && python -m app.main once`
4. Server: `docker compose up -d --build`

`interval_minutes` controls the polling cadence. `max_items_per_cycle` caps new items classified
per cycle. `max_llm_requests_per_day` caps Gemini HTTP attempts across the app, including retries
and fallback models; its counter resets at midnight Pacific time. The 400/day default is an
app-side safety cap; Gemini quotas vary by model, project, and tier, so confirm the active limit
in AI Studio and leave room for other project traffic. `story_ttl_hours` controls source recency
and how long incomplete stories remain eligible for verification.

Set `TELEGRAM_ADMIN_CHAT_IDS` to a comma-separated list of numeric Telegram user IDs, for example
`123456789,987654321`. Each admin must start a private chat with the bot using `/start`. Any configured
admin can approve or reject a story; the first action wins. `TELEGRAM_ADMIN_CHAT_ID` remains supported
for existing single-admin setups.

Every generated story requires a human decision. **Approve & publish now** sends it to the configured
platforms immediately. **Schedule** lets an admin select a free configured slot or enter a custom
`YYYY-MM-DD HH:MM [Timezone]` time; the default timezone is `Asia/Yerevan`. Scheduled posts are
published by the running app when due. Set `schedule_timezone` and `publishing_slots` in `config.yaml`
to change the default timezone and predefined slots. The app must remain online for scheduled posts
to publish on time.

Admins can select **Edit text**, send a revised text message, then review the refreshed preview and
approve or schedule it. Source attribution and required category disclaimers are retained/appended
automatically. Send `/cancel` to leave an edit or custom-time entry.
Admins can also select **Replace image**, send a JPEG, PNG, or WebP photo (up to 20 MB), and review
the refreshed preview before approving or scheduling.
**Edit images** opens a menu with **Add images**, **Replace all images**, **Replace images**, and
**Remove images**. The replace and remove actions let you select individual photos. For selected
replacements, send one replacement photo per selected image in the displayed order, then send
`/done` to save and review them. **Add images** accepts a Telegram album or individual photos; send
`/done` to finish. A post supports up to 10 images and must retain at least one. Telegram, Facebook,
and Instagram publish the full set; the existing X adapter continues to attach only the first image.

### Editorial visuals

The default 1080×1080 graphic is composed locally with OSTRACE branding, category styling, a
story-specific focal illustration (for example, Bitcoin and Ethereum get distinct coin/token
artwork), a fitted headline/subtitle, and an **EDITORIAL ILLUSTRATION** label. It is not presented
as a photograph or evidence. From a
pending post, choose **Visuals** to preview alternatives:

- **Create story-specific graphic** creates a fresh local illustration candidate without an API call.
  Crypto headlines get a Bitcoin coin, Ethereum diamond, or blockchain-node motif as appropriate.
- **Find licensed photos** searches Wikimedia Commons and only offers results with an explicit
  reusable license (CC BY 2.0/3.0/4.0, CC0, or public domain), an HTTPS Commons source page, and
  valid hosted image URL. CC BY candidates without creator attribution are excluded. The candidate
  preview includes credit, source, license, source date when available, retrieval time, and
  crop/branding modifications. Candidates are labeled **LICENSED IMAGE** until an editor confirms
  the content and chooses **Use as authentic photo** or **Use as archival image**.
- **Generate ...** creates an on-demand, non-photorealistic Gemini illustration. Text and branding
  are overlaid by the app, not generated in the artwork; the prompt uses the story headline to choose
  a specific visual subject rather than repeating a generic background. The API call uses `visual_generation_model`
  (default `gemini-nano-banana-3`) and consumes the same `max_llm_requests_per_day` budget as news
  analysis. Google's current model pricing lists image generation as unavailable on the free tier;
  paid-tier access is required. API or quota errors leave the active image unchanged.
- Candidates are sent as previews and do not replace the active image until an admin explicitly
  selects one. Selecting a candidate refreshes the pending approval preview. No visual is published
  automatically, and photos are not treated as verified evidence merely because they are licensed.

The current retrieval integration is Wikimedia Commons; NASA, Unsplash, and Pexels are not connected.
No new API keys or dependencies are required. The selected asset's provider, source, license,
attribution, retrieval/selection timestamps, prompt or style, and modifications are retained in the
local database. Published captions disclose AI illustrations and include photo credit, source, and
license links where applicable. If required attribution cannot fit on X, that platform post fails
explicitly rather than omitting it.

To read Telegram channels, set `TELEGRAM_API_ID/HASH`, add channels to `telegram_channels`, and run
`python -m app.main tg-login` once (`data/` keeps the session).

## Flow
ingest -> classify -> cluster -> verify (>= N distinct sources, LLM cross-check) -> write -> approval in Telegram -> publish.
Every post ends with source links. Category 2 adds "Not financial advice." Category 3 always needs manual approval.

## Notes
- X/Instagram/Facebook accounts as *sources* only work through an RSS bridge (e.g. RSSHub) and are best effort.
- Instagram publishing needs a publicly reachable image URL or the configured Facebook Page image hosting fallback.
- Tests: `pytest`