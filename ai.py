"""Local-only image tagging: BLIP captions, CLIP tags, and NSFW classification."""
import os, re, io, asyncio, logging
from PIL import Image, ImageOps
log = logging.getLogger("local_vision")
CAPTION_MODEL = os.getenv("CAPTION_MODEL", "Salesforce/blip-image-captioning-base")
NSFW_MODEL = os.getenv("NSFW_MODEL", "Falconsai/nsfw_image_detection")
CLIP_MODEL = os.getenv("CLIP_MODEL", "openai/clip-vit-base-patch32")
ENABLE_CLIP = os.getenv("ENABLE_CLIP_TAGS", "true").lower() == "true"
DEVICE = 0 if os.getenv("TORCH_DEVICE", "cpu").lower() == "cuda" else -1
MODEL = CAPTION_MODEL + " / " + NSFW_MODEL
LABELS = [
"a portrait","a group of people","a selfie","a woman","a man","a child","an animal","a dog","a cat","a bird",
"a landscape","a mountain","a beach","an ocean","a lake","a forest","a city street","a city skyline","a building",
"an indoor room","a bedroom","a living room","a kitchen","an office","a restaurant","a vehicle","a car","a motorcycle",
"a bicycle","a train","an aircraft","food","a meal","a dessert","a drink","a flower","a plant","a sports activity",
"a dance","a concert","a performance","a computer screenshot","a phone screenshot","a document","a drawing",
"a painting","digital art","anime art","a cartoon","a comic panel","a 3d render","a meme","a product photo",
"fashion","a costume","a uniform","a close-up","a full body view","a night scene","a sunset","a sunrise",
"a daytime outdoor scene","an indoor scene","a wedding","a party","a family gathering","a workout","a game"]
_pipes = {}
def _pipe(task, model):
    key=(task,model)
    if key not in _pipes:
        from transformers import pipeline
        log.info("Loading local model %s (%s)",model,task)
        _pipes[key]=pipeline(task,model=model,device=DEVICE)
    return _pipes[key]
def _slug(s): return "_".join(re.findall(r"[^\W_]+",(s or "").lower()))[:40]
def _analyze(data, context=""):
    im=ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im.thumbnail((1280,1280))
    caption=(_pipe("image-to-text",CAPTION_MODEL)(im,max_new_tokens=60)[0].get("generated_text") or "").strip()
    tags=set(_slug(w) for w in re.findall(r"[^\W_]{3,}",caption.lower()))
    child=0
    if ENABLE_CLIP:
        try:
            scored=_pipe("zero-shot-image-classification",CLIP_MODEL)(im,candidate_labels=LABELS)
            child=max((float(x.get("score",0)) for x in scored if x.get("label")=="a child"),default=0)
            for x in scored[:20]:
                if float(x.get("score",0)) >= 0.075:
                    t=re.sub(r"^(a photograph of |a |an )","",x["label"])
                    if _slug(t): tags.add(_slug(t))
        except Exception: log.exception("CLIP classification failed")
    scores=_pipe("image-classification",NSFW_MODEL)(im)
    vals={str(x.get("label","")).lower():float(x.get("score",0)) for x in scores}
    adult=max((v for k,v in vals.items() if any(q in k for q in ("nsfw","porn","explicit","adult"))),default=0)
    safe=max((v for k,v in vals.items() if any(q in k for q in ("normal","safe"))),default=0)
    if adult >= 0.55 and adult > safe and child >= 0.05: return "blocked","",[]
    if adult >= 0.55 and adult > safe: tags.update(("nsfw","adult_content"))
    tags.update(_slug(w) for w in re.findall(r"[^\W_]{3,}",(context or "").lower()))
    return "ok",caption[:600],sorted(t for t in tags if len(t)>1)[:80]
async def describe(http,data,context=""):
    try: return await asyncio.to_thread(_analyze,data,context)
    except Exception:
        log.exception("Local image analysis failed")
        return "error","",[]
