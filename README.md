# ACE Music Studio

一个本地运行的 AI 音乐创作 Web 应用，界面与交互参考 Suno，后端调用 **ComfyUI + ACE Music Flash** 生成歌曲。

![Python](https://img.shields.io/badge/Python-3.10%2B-blue) ![License](https://img.shields.io/badge/license-MIT-green)

## 功能

- **两种创作模式**：自定义模式填写曲风描述与结构化歌词；简单模式用一句话描述自动扩写歌词骨架
- **曲风预设**：内置张靓颖式情歌、抖音古风戏腔、武侠江湖、东北神曲、德语反战等常用风格，一点即填
- **生成设置**：时长（90 秒 / 3 分钟 / 4 分钟）、采样步数（15 快速 / 30 高质）、一次生成 1–2 首、随机种子
- **任务队列**：实时显示排队与生成进度，支持「再来一版」（换 seed 重生成）
- **作品库**：卡片式展示，在线播放（悬浮播放器，支持拖动进度），下载 FLAC 无损 / MP3，删除
- **本地持久化**：任务与作品元数据保存在 `jobs.json`，重启不丢失
- **结尾自动优化**：生成后自适应检测结尾，撞时长上限被硬截断的歌自动加余弦淡出，自然收尾的歌保持原样（作品卡片显示「结尾优化」标记）
- **歌词容量预检**：写歌词时实时提示行数是否超出当前时长的容量，避免结尾唱不完
- **引擎健壮性**：生成中若 ComfyUI 意外退出会快速报错（不再长时间空等），提交前也会检查引擎状态
- **零第三方 Python 依赖**：后端仅用 Python 标准库

## 前置依赖

1. **Python 3.10+**
2. **ComfyUI**，已部署 [Comfy-Org/ACE-Music-V1-Flash](https://huggingface.co/Comfy-Org/ACE-Music-V1-Flash) 模型：
   - 模型文件：`models/checkpoints/ace_music_v1_flash_int8_convrot.safetensors`
   - ComfyUI 核心需包含 ACE Music Flash 节点（`AceMusicFlashGenerateABC`、`TextEncodeAceMusicFlash` 等；官方 2026-12-11 之后的版本自带）
3. **ffmpeg**（用于 FLAC → MP3 转码），需在 PATH 中或手动指定路径
4. 支持 CUDA 的显卡（推荐 ≥ 8GB 显存；RTX 4090 24GB 下 3 分钟 / 30 步约 2 分钟出一首）

## 快速开始（Windows）

```bat
:: 双击运行，或命令行执行
启动Web.bat
```

然后浏览器打开 <http://127.0.0.1:8210>，首次使用点右上角「启动引擎」拉起 ComfyUI（约 1–2 分钟），之后保持页面开启即可。

macOS / Linux：

```bash
python3 server.py
```

## 配置

所有路径与端口均可通过环境变量覆盖，默认值指向开发者本机环境：

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `COMFY_DIR` | `E:\ComfyUI-aki-v3.2\ComfyUI` | ComfyUI 根目录 |
| `COMFY_PY` | `E:\ComfyUI-aki-v3.2\python\python.exe` | ComfyUI 使用的 Python 解释器 |
| `COMFY_OUT` | `<COMFY_DIR>\output` | ComfyUI 音频输出目录 |
| `COMFY_HOST` | `http://127.0.0.1:8199` | ComfyUI 服务地址（配合已有实例时使用） |
| `COMFY_PORT` | `8199` | 自动拉起 ComfyUI 时监听的端口 |
| `FFMPEG` | `C:\ffmpeg\bin\ffmpeg.exe` | ffmpeg 可执行文件路径 |
| `WEB_PORT` | `8210` | 本 Web 应用监听端口 |

示例（在启动前设置）：

```bat
set COMFY_DIR=D:\ComfyUI\ComfyUI
set COMFY_PY=D:\ComfyUI\python\python.exe
set FFMPEG=ffmpeg
python server.py
```

## 目录结构

```
ace_web/
├── server.py        # 后端：静态托管、任务队列、ComfyUI 调用、转码、音频流
├── index.html       # 前端：单页应用（类 Suno 界面）
├── 启动Web.bat      # Windows 一键启动脚本
├── songs/           # 生成的音频输出（运行时创建，已 gitignore）
├── jobs.json        # 任务持久化数据（运行时创建，已 gitignore）
└── engine.log       # ComfyUI 引擎日志（运行时创建，已 gitignore）
```

## 说明

- 服务仅绑定本地地址，不带用户鉴权，**请勿直接暴露到公网**。
- 自动拉起的 ComfyUI 是 Web 服务的子进程：关闭 Web 服务会连带停止引擎；若引擎离线，在页面点「启动引擎」重新拉起即可。若你已手动运行 ComfyUI，设置 `COMFY_HOST` 指向它即可，无需自动拉起。
- 生成链路使用单文件 checkpoint `ace_music_v1_flash_int8_convrot.safetensors`；更换模型需同步修改 `server.py` 中的 `CKPT` 常量。
- 歌词中的 `[Outro]` 建议只写纯器乐提示（如 `(instrumental fade out)`），让模型唱完后自然淡出，避免撞上时长上限导致结尾被硬截断。
