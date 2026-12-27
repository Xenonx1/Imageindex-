# Telegram Image Indexer — local vision edition

This project retains the original Telethon/MongoDB indexer, commands, torrent and filename tagging, batch tagging, topic/album context, inline search and pagination. The remote OpenAI-compatible vision API is replaced by local Hugging Face inference. No AI API key or hosted inference endpoint is used.

## Local models
- BLIP (`Salesforce/blip-image-captioning-base`) creates image captions.
- CLIP (`openai/clip-vit-base-patch32`) classifies scenes/objects against a searchable vocabulary and adds tags.
- `Falconsai/nsfw_image_detection` adds `nsfw` and `adult_content` tags when its score exceeds the threshold.
- Existing album, topic, filename, torrent and `/batch` context is also indexed.

Models are downloaded at first startup and then run on the Render instance. This is API-free inference, not a model-free system. Classifiers can make mistakes; NSFW classification does not establish age, consent, identity, or legality. Do not use it for age verification. The bot does not identify real people.

## Render
1. Create MongoDB (Atlas works) and allow Render to connect.
2. Push this project to your GitHub repository and create a Render Blueprint from `render.yaml`.
3. Set `API_ID`, `API_HASH`, `BOT_TOKEN`, `MONGODB_URL`, and `ADMIN_ID`.
4. Enable inline mode with @BotFather `/setinline`.
5. Add the bot to source chats with required permissions.
6. Send `/add <chat_id>`, then `/index <chat_id>`.

Use a Render instance with at least 4 GB RAM; 8 GB is preferable with CLIP enabled. The persistent 5 GB disk caches model weights. Render free instances are not suitable for this workload. CPU inference can be slow. `ENABLE_CLIP_TAGS=false` reduces memory but also reduces scene/object tags.

## Optional environment variables
- `ENABLE_CLIP_TAGS=false`
- `CAPTION_MODEL`, `NSFW_MODEL`, `CLIP_MODEL`
- `TORCH_DEVICE=cuda` only on a compatible CUDA host
- `AI_DELAY=2`
- `PUBLIC_INLINE=true` to permit public inline searches (default admin-only)

Telegram API credentials, MongoDB, and source-chat access are still required. Those are not AI services.

## Important update for existing deployments

After deploying this version, use `/add @channelusername` again for each source
chat so the running process refreshes its Telegram entity cache. The indexer no
longer posts a visible `.` probe message to determine the newest message ID.
It reads the newest message directly. If the bot account cannot read channel
history, a bot token alone is insufficient for historical indexing: use an
authorized Telegram user session with suitable access (a separate reader-client
configuration is required for that deployment).

If Render logs still mention `trycloudflare.com`, the service is not running this
archive's `ai.py`/`bot.py`: check the Render service's Git branch, latest commit,
root directory and build cache, then deploy the commit containing this version.
The local `ai.py` contains no Cloudflare URL, `trycloudflare` string, or remote
AI HTTP request.


## Historical indexing with a Telegram user session

Telegram restricts `GetHistoryRequest` for bot accounts. Set `SESSION_STRING` in
Render to a **user-account Telethon StringSession** for an account that is already
a member of every source channel. The bot token remains the command/inline bot;
the user session is only the historical reader and photo fetcher.

Add `SESSION_STRING` as a Render secret environment variable (never commit it to
GitHub, paste it in logs, or share it in chat). Generate it with a trusted
Telethon StringSession generator on your own machine. Treat it like your account
password: anyone holding it may be able to access your Telegram account. If it
is exposed, revoke active sessions in Telegram Settings > Devices and generate
a new one. Keep two-factor authentication enabled.

After setting the variable, redeploy, then use `/add @channelusername` and
`/index <chat_id>`. The reader account must be able to view the channel history.
