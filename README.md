# Telegram image search bot

Environment: API_ID, API_HASH, BOT_TOKEN, MONGODB_URL, ADMIN_ID, AI_KEY (console.groq.com)
Optional: AI_URL, AI_MODEL, AI_DELAY (seconds between images), PUBLIC_INLINE=true

1. @BotFather: /setinline
2. Upload these files to GitHub, deploy on Render.
3. Make the bot admin (with delete permission; post permission in channels).
4. Send the bot /add -100..., then /index -100... and /help.

## Other AI providers
Set AI_URL to any OpenAI-compatible endpoint that accepts images (ending in /v1), plus AI_KEY and AI_MODEL.
This also works with a JoyCaption server you host on a GPU (vLLM). Then send /retry.
