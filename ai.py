"""Any OpenAI-compatible vision API. Defaults to Groq."""
import os, re, base64, aiohttp

URL = os.getenv("AI_URL", "https://api.groq.com/openai/v1").rstrip("/")
KEY = os.getenv("AI_KEY", "")
MODEL = os.getenv("AI_MODEL", "qwen/qwen3.8-27b")
PROMPT = """If this image is sexual or shows nudity and anyone in it could be under 18, reply only: BLOCK
Otherwise reply in exactly this format:
CAPTION: one or two factual sentences about what is visible, including readable text
TAGS: 10 to 15 lowercase English hashtags"""

class Busy(Exception):
    def __init__(self, wait, why):
        super().__init__(why)
        self.wait = wait

async def describe(http, data):
    """Returns (status, caption, tags)."""
    image = "data:image/jpeg;base64," + base64.b64encode(data).decode()
    body = {"model": MODEL, "max_tokens": 800, "temperature": 0.2, "messages": [{"role": "user", "content": [
        {"type": "text", "text": PROMPT}, {"type": "image_url", "image_url": {"url": image}}]}]}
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
    if text.upper().startswith("BLOCK"):
        return "blocked", "", []
    found = re.search(r"CAPTION:\s*(.*?)\s*TAGS:(.*)", text, re.S | re.I)
    if not found:
        return "refused", "", []
    return "ok", found[1], list(dict.fromkeys(t.lower() for t in re.findall(r"#(\w+)", found[2])))
