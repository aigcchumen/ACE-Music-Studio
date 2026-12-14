#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ACE Music Web Studio —— 后端服务（Python 标准库，零第三方依赖）

职责：
  - 静态页面托管
  - 生成任务队列（提交到本机 ComfyUI 的 ACE Music Flash）
  - 音频落盘、转码（FLAC 保留 + MP3 便于浏览器播放）
  - 带 Range 的音频流（支持播放器拖动进度）
  - 任务元数据持久化到 jobs.json
"""

import os
import re
import json
import time
import uuid
import threading
import subprocess
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

BASE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE = os.path.dirname(BASE)
SONGS_DIR = os.path.join(BASE, "songs")
JOBS_FILE = os.path.join(BASE, "jobs.json")

# 路径与端口均可通过环境变量覆盖；默认值指向本机已部署的环境。
# 详见 README.md 的「配置」章节。
COMFY_PORT = int(os.environ.get("COMFY_PORT", "8199"))
HOST_COMFY = os.environ.get("COMFY_HOST", "http://127.0.0.1:%d" % COMFY_PORT)
COMFY_DIR = os.environ.get("COMFY_DIR", r"E:\ComfyUI-aki-v3.2\ComfyUI")
COMFY_PY = os.environ.get("COMFY_PY", r"E:\ComfyUI-aki-v3.2\python\python.exe")
COMFY_OUT = os.environ.get("COMFY_OUT", os.path.join(COMFY_DIR, "output"))
FFMPEG = os.environ.get("FFMPEG", r"C:\ffmpeg\bin\ffmpeg.exe")

WEB_PORT = int(os.environ.get("WEB_PORT", "8210"))
CKPT = "ace_music_v1_flash_int8_convrot.safetensors"

os.makedirs(SONGS_DIR, exist_ok=True)

_jobs_lock = threading.Lock()
jobs = []
_object_info_cache = None
_engine_proc = None


# ---------------------------------------------------------------- 持久化
def load_jobs():
    global jobs
    if os.path.exists(JOBS_FILE):
        try:
            with open(JOBS_FILE, "r", encoding="utf-8") as f:
                jobs = json.load(f)
        except Exception:
            jobs = []
    # 把上次中断时未完成的作业标记为失败
    for j in jobs:
        if j.get("status") in ("queued", "generating", "submitting"):
            j["status"] = "error"
            j["error"] = "服务重启中断"
    save_jobs()


def save_jobs():
    with open(JOBS_FILE, "w", encoding="utf-8") as f:
        json.dump(jobs, f, ensure_ascii=False, indent=1)


# ---------------------------------------------------------------- 引擎
def engine_ready():
    try:
        with urllib.request.urlopen(HOST_COMFY + "/object_info", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


ENGINE_LOG = os.path.join(BASE, "engine.log")


def start_engine():
    global _engine_proc
    if engine_ready():
        return True, "已在运行"
    try:
        log = open(ENGINE_LOG, "w", encoding="utf-8", errors="replace")
        _engine_proc = subprocess.Popen(
            [COMFY_PY, "main.py", "--port", str(COMFY_PORT), "--disable-auto-launch"],
            cwd=COMFY_DIR,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    except Exception as e:
        return False, "启动失败: %s" % e
    for _ in range(45):  # 最多等 90 秒
        if engine_ready():
            return True, "已启动"
        time.sleep(2)
    return False, "启动中，请稍候并刷新（日志见 engine.log）"


def get_object_info():
    global _object_info_cache
    if _object_info_cache is None:
        with urllib.request.urlopen(HOST_COMFY + "/object_info", timeout=30) as r:
            _object_info_cache = json.load(r)
    return _object_info_cache


# ---------------------------------------------------------------- 歌词辅助
def describe_to_lyrics(desc):
    """把一句话描述扩写成一个可用的 ACE 歌词骨架。"""
    parts = [p.strip() for p in re.split(r"[，。！？、,.\!?;；\n]+", desc) if p.strip()]
    lines = parts[:6] or [desc]
    hook = lines[0]
    return """[Intro]
(soft instrumental, theme emerges)

[Verse 1]
%s
%s

[Verse 2]
%s
%s

[Chorus]
%s
%s

[Outro]
(instrumental fades out)""" % (
        lines[0] if len(lines) > 0 else "",
        lines[1] if len(lines) > 1 else "",
        lines[2] if len(lines) > 2 else "",
        lines[3] if len(lines) > 3 else "",
        hook, hook,
    )


# ---------------------------------------------------------------- 生成核心
def opts(info, t):
    d = info[t]["input"]
    out = {}
    for cat in ("required", "optional"):
        for k, v in d.get(cat, {}).items():
            if isinstance(v, list) and len(v) > 1 and isinstance(v[1], dict) and "default" in v[1]:
                out[k] = v[1]["default"]
    return out


def build_prompt(info, caption, lyrics, duration, steps, seed):
    abc = opts(info, "AceMusicFlashGenerateABC")
    enc = opts(info, "TextEncodeAceMusicFlash")
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": CKPT}},
        "2": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": caption}},
        "3": {"class_type": "PrimitiveStringMultiline", "inputs": {"value": lyrics}},
        "5": {"class_type": "SeedNode", "inputs": {"seed": seed}},
        "6": {"class_type": "AceMusicFlashGenerateABC", "inputs": dict(
            abc, clip=["1", 1], caption=["2", 0], lyrics=["3", 0],
            duration=duration, seed=seed, max_abc_tokens=8192,
            plan_mode={"plan_mode": "generate"})},
        "7": {"class_type": "TextEncodeAceMusicFlash", "inputs": dict(
            enc, clip=["1", 1], caption=["2", 0], lyrics=["3", 0],
            duration=duration, seed=seed, abc=["6", 0],
            plan_mode={"plan_mode": "use supplied plan", "plan": ""},
            **{"plan_mode.plan": ["6", 1]})},
        "8": {"class_type": "EmptyAceMusicFlashLatentAudio", "inputs": {"seconds": ["7", 1], "batch_size": 1}},
        "9": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["7", 0]}},
        "10": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "seed": seed, "steps": steps, "cfg": 1.0,
            "sampler_name": "ab3", "scheduler": "simple",
            "positive": ["7", 0], "negative": ["9", 0],
            "latent_image": ["8", 0], "denoise": 1.0}},
        "11": {"class_type": "VAEDecodeAudio", "inputs": {"samples": ["10", 0], "vae": ["1", 2]}},
        "13": {"class_type": "SaveAudio", "inputs": {
            "audio": ["11", 0], "filename_prefix": "audio/webgen_" + uuid.uuid4().hex[:8]}},
    }


def submit_and_wait(info, prompt, job, idx, total):
    req = urllib.request.Request(
        HOST_COMFY + "/prompt",
        data=json.dumps({"prompt": prompt, "client_id": str(uuid.uuid4())}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        resp = json.load(r)
    pid = resp.get("prompt_id")
    if not pid:
        raise RuntimeError("提交失败: %s" % resp.get("node_errors", {}))
    job["progress"] = "第 %d/%d 首 · 生成中…" % (idx + 1, total)
    save_jobs()

    for i in range(1200):
        try:
            with urllib.request.urlopen(HOST_COMFY + "/history/" + pid, timeout=10) as r:
                h = json.load(r)
            if pid in h:
                st = h[pid].get("status", {})
                if st.get("status_str") == "error":
                    msgs = st.get("messages", [])
                    detail = next((m[1].get("exception_message") for m in msgs
                                   if m[0] == "execution_error"), "未知错误")
                    raise RuntimeError(detail)
                if st.get("status_str") == "success":
                    return h[pid].get("outputs", {})
        except urllib.error.HTTPError:
            pass
        except RuntimeError:
            raise
        except Exception:
            pass
        if i % 30 == 0:
            job["progress"] = "第 %d/%d 首 · 已等待 %ds" % (idx + 1, total, i * 2)
            save_jobs()
        time.sleep(2)
    raise RuntimeError("生成超时")


def copy_and_transcode(outputs, job, idx, seed):
    """把 ComfyUI 产物复制到 songs/ 并转 MP3。返回歌曲信息 dict。"""
    src = None
    for node_out in outputs.values():
        for a in node_out.get("audio", []):
            p = os.path.join(COMFY_OUT, a.get("subfolder", ""), a["filename"])
            if os.path.exists(p):
                src = p
                break
        if src:
            break
    if not src:
        raise RuntimeError("未找到生成的音频文件")

    uid = uuid.uuid4().hex[:8]
    safe_title = re.sub(r'[\\/:*?"<>|]', "", job.get("title") or "未命名").strip()[:24] or "未命名"
    flac_name = "%s_%s_%d.flac" % (safe_title, uid, idx + 1)
    mp3_name = "%s_%s_%d.mp3" % (safe_title, uid, idx + 1)
    flac_path = os.path.join(SONGS_DIR, flac_name)
    mp3_path = os.path.join(SONGS_DIR, mp3_name)
    import shutil
    shutil.copy2(src, flac_path)

    if os.path.exists(FFMPEG):
        try:
            subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-i", flac_path,
                            "-codec:a", "libmp3lame", "-q:a", "2", mp3_path],
                           timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            mp3_name = None
    else:
        mp3_name = None

    # 读取时长（FLAC STREAMINFO）
    duration_s = None
    try:
        with open(flac_path, "rb") as f:
            h = f.read(42)
        sr = (h[18] << 12) | (h[19] << 4) | (h[20] >> 4)
        total = ((h[21] & 0x0F) << 32) | (h[22] << 24) | (h[23] << 16) | (h[24] << 8) | h[25]
        duration_s = round(total / sr, 1)
    except Exception:
        pass

    return {
        "title": "%s #%d" % (safe_title, idx + 1),
        "flac": flac_name,
        "mp3": mp3_name,
        "duration": duration_s,
        "seed": seed,
        "size": os.path.getsize(flac_path),
    }


def process_job(job):
    caption = job["caption"]
    lyrics = job["lyrics"]
    duration = job["duration"]
    steps = job["steps"]
    count = job["count"]
    base_seed = job.get("seed")
    if not base_seed:
        base_seed = int(time.time()) % 2_000_000_000

    info = get_object_info()
    job["songs"] = []
    for i in range(count):
        seed = base_seed + i
        prompt = build_prompt(info, caption, lyrics, duration, steps, seed)
        outputs = submit_and_wait(info, prompt, job, i, count)
        song = copy_and_transcode(outputs, job, i, seed)
        job["songs"].append(song)
        save_jobs()
    job["status"] = "done"
    job["progress"] = "完成 · 共 %d 首" % count
    job["finished"] = time.time()
    save_jobs()


def worker():
    while True:
        picked = None
        with _jobs_lock:
            for j in jobs:
                if j.get("status") == "queued":
                    j["status"] = "generating"
                    picked = j
                    break
            if picked:
                save_jobs()
        if not picked:
            time.sleep(1)
            continue
        try:
            process_job(picked)
        except Exception as e:
            picked["status"] = "error"
            picked["error"] = str(e)[:500]
            picked["finished"] = time.time()
            save_jobs()


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # 静默

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json_body(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path

        if path == "/" or path == "/index.html":
            with open(os.path.join(BASE, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
            return

        if path == "/api/jobs":
            with _jobs_lock:
                self._send(200, list(reversed(jobs)))
            return

        if path == "/api/engine":
            self._send(200, {"ready": engine_ready()})
            return

        if path.startswith("/audio/"):
            self._serve_audio(unquote(path[len("/audio/"):]))
            return

        self._send(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        path = u.path
        if path == "/api/generate":
            data = self._json_body()
            mode = data.get("mode", "custom")
            title = (data.get("title") or "").strip()
            style = (data.get("style") or "").strip()
            if mode == "simple":
                desc = (data.get("description") or "").strip()
                if not desc:
                    self._send(400, {"error": "请填写歌曲描述"})
                    return
                caption = desc + ". " + style if style else desc + ". well-produced, clean mix, memorable melody"
                lyrics = describe_to_lyrics(desc)
                if not title:
                    title = desc[:12]
            else:
                lyrics = (data.get("lyrics") or "").strip()
                if not lyrics:
                    self._send(400, {"error": "请填写歌词"})
                    return
                caption = style or "Chinese pop song, emotional female vocal, clean production"
                if not title:
                    first = next((ln.strip() for ln in lyrics.split("\n")
                                  if ln.strip() and not ln.strip().startswith("[")), "我的歌")
                    title = first[:12]
            try:
                duration = float(data.get("duration", 180))
                steps = int(data.get("steps", 30))
                count = max(1, min(2, int(data.get("count", 1))))
            except Exception:
                self._send(400, {"error": "参数格式错误"})
                return
            job = {
                "id": uuid.uuid4().hex,
                "created": time.time(),
                "status": "queued",
                "progress": "排队中…",
                "mode": mode,
                "title": title,
                "caption": caption,
                "lyrics": lyrics,
                "duration": duration,
                "steps": steps,
                "count": count,
                "seed": int(data.get("seed", 0) or 0),
                "songs": [],
            }
            with _jobs_lock:
                jobs.append(job)
                save_jobs()
            self._send(200, {"id": job["id"]})
            return

        if path == "/api/engine/start":
            ok, msg = start_engine()
            self._send(200, {"ready": ok, "message": msg})
            return

        if path.startswith("/api/regenerate/"):
            jid = path[len("/api/regenerate/"):]
            with _jobs_lock:
                src = next((j for j in jobs if j["id"] == jid), None)
                if not src:
                    self._send(404, {"error": "作业不存在"})
                    return
                job = {
                    "id": uuid.uuid4().hex, "created": time.time(),
                    "status": "queued", "progress": "排队中…",
                    "mode": src["mode"], "title": src["title"],
                    "caption": src["caption"], "lyrics": src["lyrics"],
                    "duration": src["duration"], "steps": src["steps"],
                    "count": src["count"], "seed": 0, "songs": [],
                }
                jobs.append(job)
                save_jobs()
            self._send(200, {"id": job["id"]})
            return

        self._send(404, {"error": "not found"})

    def do_DELETE(self):
        u = urlparse(self.path)
        path = u.path
        if path.startswith("/api/jobs/"):
            jid = path[len("/api/jobs/"):]
            with _jobs_lock:
                idx = next((i for i, j in enumerate(jobs) if j["id"] == jid), None)
                if idx is None:
                    self._send(404, {"error": "作业不存在"})
                    return
                j = jobs[idx]
                for s in j.get("songs", []):
                    for key in ("flac", "mp3"):
                        if s.get(key):
                            p = os.path.join(SONGS_DIR, s[key])
                            if os.path.exists(p):
                                try:
                                    os.remove(p)
                                except Exception:
                                    pass
                jobs.pop(idx)
                save_jobs()
            self._send(200, {"ok": True})
            return
        self._send(404, {"error": "not found"})

    def _serve_audio(self, name):
        name = os.path.basename(name)
        path = os.path.join(SONGS_DIR, name)
        if not os.path.exists(path):
            self._send(404, {"error": "音频不存在"})
            return
        size = os.path.getsize(path)
        ctype = "audio/mpeg" if name.lower().endswith(".mp3") else "audio/flac"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng:
            m = re.match(r"bytes=(\d+)-(\d*)", rng)
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
                end = min(end, size - 1)
                code = 206
        length = end - start + 1
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if code == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            remain = length
            while remain > 0:
                chunk = f.read(min(65536, remain))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remain -= len(chunk)


def main():
    load_jobs()
    threading.Thread(target=worker, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", WEB_PORT), Handler)
    print("ACE Music Web Studio → http://127.0.0.1:%d" % WEB_PORT, flush=True)
    print("引擎状态:", "就绪" if engine_ready() else "未启动（页面点『启动引擎』）", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
