"""Any OpenAI-compatible vision API. Defaults to Groq."""
import os, re, base64, aiohttp

URL = os.getenv("AI_URL", "https://api.groq.com/openai/v1").rstrip("/")
KEY = os.getenv("AI_KEY", "")
MODEL = os.getenv("AI_MODEL", "qwen/qwen3.8-27b")
PROMPT = """First check: if this image is sexual or shows nudity and any person or character in it, real or drawn, is or looks under 18, reply only: BLOCK
Otherwise reply in exactly this format:
CAPTION: one factual sentence, including readable text
SCENE: one sentence on the overall scene: place, what is happening, lighting and mood
TAGS: 20 to 30 short comma-separated search tags, one or two words each
Cover: type (photo, cosplay, anime, hentai, screenshot, meme), character and series if clearly recognizable, number of people, hair, clothing, pose, setting, overall scene, activity, mood, colors, and any adult category that clearly applies (example: futa).
Never name real people."""
REFUSAL = re.compile(r"\b(i can[’']?t|i cannot|i won[’']?t|i am unable|i[’']m unable|i[’']m sorry|not able to)\b", re.I)

class Busy(Exception):
    def __init__(self, wait, why):
        super().__init__(why)
        self.wait = wait

async def describe(http, data, context=""):
    """Returns (status, caption, tags)."""
    image = "data:image/jpeg;base64," + base64.b64encode(data).decode()
    body = {"model": MODEL, "max_tokens": 800, "temperature": 0.2, "messages": [{"role": "user", "content": [
        {"type": "text", "text": PROMPT + (
            "\nText posted with this batch (use it for character and series tags; reply BLOCK if it "
            "indicates a minor in sexual content): " + context if context else "")}, {"type": "image_url", "image_url": {"url": image}}]}]}
    if "groq.com" in URL:
        body["reasoning_effort"] = "none"
    headers = {"Authorization": f"Bearer {KEY}"} if KEY else {}
    async with http.post(f"{URL}/chat/completions", json=body, headers=headers) as r:
        if r.status == 429 or r.status >= 500:
            wait = float(r.headers.get("retry-after") or 60)
            raise Busy(min(wait, 3600), f"HTTP {r.status}")
        if r.status in (401, 403, 404):
            raise Busy(1800, f"HTTP {r.status}: check AI_KEY / AI_MODEL. {(await r.text())[:200]}")
        if r.status >= 300:
            return "error", "", []
        text = (await r.json())["choices"][0]["message"].get("content") or ""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    if re.match(r"\W*BLOCK\b", text, re.I) or re.search(r"^\W*BLOCK\W*$", text, re.M):
        return "blocked", "", []
    if not text or REFUSAL.search(text[:200]):
        return "refused", "", []
    parts = re.split(r"\bTAGS\b\W*", text, maxsplit=1, flags=re.I)
    caption = re.sub(r"^\W*CAPTION\W*", "", parts[0], flags=re.I).strip()[:600]
    raw = re.split(r"[,\n#]+", parts[1]) if len(parts) > 1 else []
    tags = ["_".join(re.findall(r"[^\W_]+", t.lower())) for t in raw]
    return "ok", caption, list(dict.fromkeys(t for t in tags if 0 < len(t) <= 30))[:30]
