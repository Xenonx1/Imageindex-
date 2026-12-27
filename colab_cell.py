!pip -q install pymongo
import os, re, subprocess, time
from google.colab import userdata
from pymongo import MongoClient

def get(path, url):
    if not os.path.exists(path):
        subprocess.run(["wget", "-q", "--show-progress", "-O", path + ".part", url], check=True)
        os.rename(path + ".part", path)

HF = "https://huggingface.co/"
get("kcpp", "https://github.com/LostRuins/koboldcpp/releases/latest/download/koboldcpp-linux-x64")
get("model.gguf", HF + "mradermacher/llama-joycaption-beta-one-hf-llava-GGUF/resolve/main/llama-joycaption-beta-one-hf-llava.Q4_K_M.gguf")
get("mmproj.gguf", HF + "concedo/llama-joycaption-beta-one-hf-llava-mmproj-gguf/resolve/main/llama-joycaption-beta-one-llava-mmproj-model-f16.gguf")
os.chmod("kcpp", 0o755)
settings = MongoClient(userdata.get("MONGODB_URL")).get_default_database(default="img_bot").settings

while True:
    p = subprocess.Popen("./kcpp --model model.gguf --mmproj mmproj.gguf --usecuda --gpulayers 99 "
                         "--contextsize 4096 --remotetunnel".split(),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    sent = None
    try:
        for line in p.stdout:
            print(line, end="")
            found = re.search(r"https://[\w-]+\.trycloudflare\.com", line)
            if found and found[0] != sent:
                sent = found[0]
                try:
                    settings.update_one({"_id": "ai"}, {"$set": {"url": sent + "/v1"}}, upsert=True)
                    print(">>> Address sent to the bot")
                except Exception as exc:
                    print(">>> Could not send address:", exc)
    finally:
        p.kill()
    print(">>> Server stopped, restarting in 10 seconds")
    time.sleep(10)
