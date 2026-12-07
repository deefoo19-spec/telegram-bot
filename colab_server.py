# الصق هذا كله في خلية Colab (Runtime > Change runtime type > T4 GPU) وشغّله
MODE = "flux"  # "flux": أقوى توليد من البرومبت (بدون توليد بنفس الوجه) | "sdxl": أضعف بس يدعم الوجه
# T4 (15GB) ما يتسع لـ FLUX و SDXL مع بعض، فكل تشغيل يحمّل واحد بس
import subprocess, sys, re, threading, io, secrets
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "diffusers", "transformers", "accelerate", "flask", "bitsandbytes", "sentencepiece", "protobuf"], check=True)
subprocess.run("wget -q https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -O cloudflared && chmod +x cloudflared", shell=True, check=True)

import torch
from diffusers import AutoPipelineForText2Image, FluxPipeline, PipelineQuantizationConfig
from flask import Flask, request, send_file

from PIL import Image
from transformers import AutoProcessor, AutoModelForImageTextToText

vp = AutoProcessor.from_pretrained("Qwen/Qwen2-VL-2B-Instruct", max_pixels=512 * 28 * 28)
vm = AutoModelForImageTextToText.from_pretrained("Qwen/Qwen2-VL-2B-Instruct", torch_dtype=torch.float16).to("cuda")
vm.to("cpu")  # T4 can't hold the image model + vision model; swap the vision model in only while used
if MODE == "flux":
    # 4-bit so the 12B transformer + T5 fit in T4 VRAM; bf16 because T5 overflows in fp16
    pipe = FluxPipeline.from_pretrained("black-forest-labs/FLUX.1-schnell", torch_dtype=torch.bfloat16,
        quantization_config=PipelineQuantizationConfig(quant_backend="bitsandbytes_4bit",
            quant_kwargs={"load_in_4bit": True, "bnb_4bit_quant_type": "nf4", "bnb_4bit_compute_dtype": torch.bfloat16},
            components_to_quantize=["transformer", "text_encoder_2"])).to("cuda")
else:
    pipe = AutoPipelineForText2Image.from_pretrained("stabilityai/sdxl-turbo", torch_dtype=torch.float16, variant="fp16").to("cuda")
    pipe.load_ip_adapter("h94/IP-Adapter", subfolder="sdxl_models", weight_name="ip-adapter-plus-face_sdxl_vit-h.safetensors", image_encoder_folder="models/image_encoder")
    pipe.vae.to(torch.float32)  # this diffusers build keeps some VAE layers fp32; decode fully in fp32
BLANK = Image.new("RGB", (224, 224))
lock = threading.Lock()
app = Flask(__name__)
KEY = secrets.token_urlsafe(16)

@app.before_request
def auth():  # the tunnel URL is public; only the bot knows the key
    if not secrets.compare_digest(request.headers.get("X-Key", ""), KEY):
        return "unauthorized", 401

def run(prompt, face=None):
    if MODE == "flux":
        if face:
            return "التوليد بنفس الوجه يحتاج MODE = \"sdxl\" في Colab", 501
        with lock:
            img = pipe(prompt, num_inference_steps=4, guidance_scale=0.0, height=1024, width=1024, max_sequence_length=256).images[0]
        buf = io.BytesIO(); img.save(buf, "PNG"); buf.seek(0)
        return send_file(buf, mimetype="image/png")
    with lock:  # ip-adapter scale is shared pipeline state
        pipe.set_ip_adapter_scale(0.7 if face else 0.0)
        lat = pipe(prompt, ip_adapter_image=face or BLANK, num_inference_steps=4, guidance_scale=0.0, output_type="latent").images
        with torch.no_grad():
            x = pipe.vae.decode(lat.float() / pipe.vae.config.scaling_factor).sample
        img = pipe.image_processor.postprocess(x)[0]
    buf = io.BytesIO(); img.save(buf, "PNG"); buf.seek(0)
    return send_file(buf, mimetype="image/png")

# POST image: with ?prompt= -> new image keeping the face, without -> prompt text
@app.post("/describe")
def describe():
    img = Image.open(io.BytesIO(request.get_data())).convert("RGB")
    if p := request.args.get("prompt"):
        return run(p, img)
    msgs = [{"role": "user", "content": [{"type": "image"}, {"type": "text", "text": "Write a detailed English text-to-image prompt that would recreate this image: subject, style, composition, lighting, colors, camera/lens, mood. Output only the prompt."}]}]
    with lock:
        vm.to("cuda")
        try:
            inp = vp(text=[vp.apply_chat_template(msgs, add_generation_prompt=True)], images=[img], return_tensors="pt").to("cuda", torch.float16)
            out = vm.generate(**inp, max_new_tokens=300)
        finally:
            vm.to("cpu"); torch.cuda.empty_cache()
    return vp.batch_decode(out[:, inp.input_ids.shape[1]:], skip_special_tokens=True)[0]

@app.get("/")
def gen():
    return run(request.args.get("prompt", ""))

threading.Thread(target=lambda: app.run(port=5000), daemon=True).start()
tunnel = subprocess.Popen(["./cloudflared", "tunnel", "--url", "http://localhost:5000"], stderr=subprocess.PIPE, text=True)
for line in tunnel.stderr:
    if m := re.search(r"https://[\w-]+\.trycloudflare\.com", line):
        print("\n✅ حط هذا في SD_URL:\n", m.group(), "\n🔑 وهذا في SD_KEY:\n", KEY); break
tunnel.wait()
