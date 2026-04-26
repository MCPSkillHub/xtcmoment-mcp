from mcp.server import Server
from mcp.server.models import InitializationOptions, ServerCapabilities
from mcp.types import Tool, TextContent, ImageContent, CallToolResult
from pathlib import Path
import mcp.server.stdio
import json
import base64
import logging
import colorama
import platform
import tempfile
import asyncio
import time
import httpx
import subprocess
try:
    from .xtcmomentutils.parser import MomentDBParser
    from .fetch_db import fetch_db, flush_moment
except ImportError:
    from xtcmomentutils.parser import MomentDBParser
    from fetch_db import fetch_db, flush_moment

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
colorama.init(autoreset=True, strip=False, convert=platform.system() == "Windows")
logging.addLevelName(logging.INFO, colorama.Fore.LIGHTBLUE_EX + "INFO" + colorama.Style.RESET_ALL)
logging.addLevelName(logging.WARNING, colorama.Fore.YELLOW + "WARNING" + colorama.Style.RESET_ALL)
logging.addLevelName(logging.ERROR, colorama.Fore.RED + "ERROR" + colorama.Style.RESET_ALL)

logger = logging.getLogger(__name__)
server = Server("moment-server")


def _fetch_and_parse(device_id: str | None = None) -> list[dict]:
    """Pull DB from device via ADB, parse, return moments list."""
    db_path = fetch_db(device_id)
    parser = MomentDBParser(db_path)
    moments = parser.get_json_object("moment").get("moment", [])
    parser.close()
    db_path.unlink(missing_ok=True)
    logger.info(f"Fetched {len(moments)} moments from device={device_id or 'auto'}")
    return moments


def _fetch_comments(device_id: str | None = None) -> list[dict]:
    """Pull DB from device via ADB, parse, return comments list."""
    db_path = fetch_db(device_id)
    parser = MomentDBParser(db_path)
    comments = parser.get_json_object("moment_comment").get("moment_comment", [])
    parser.close()
    db_path.unlink(missing_ok=True)
    logger.info(f"Fetched {len(comments)} comments from device={device_id or 'auto'}")
    return comments


async def _fetch_image_http(url: str) -> bytes | None:
    """Fetch image bytes from an HTTP URL."""
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as cli:
            resp = await cli.get(url)
            resp.raise_for_status()
            return resp.content
    except Exception:
        return None


def _extract_frames(video_data: bytes, max_frames: int = 20) -> list[bytes]:
    """Extract evenly-spaced frames from video bytes using ffmpeg."""
    tmp_dir = Path(tempfile.mkdtemp())
    video_path = tmp_dir / "input.mp4"
    video_path.write_bytes(video_data)

    try:
        # Probe duration
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video_path)],
            capture_output=True, text=True, timeout=30
        )
        duration = float(result.stdout.strip())
        logger.info(f"Video duration: {duration:.1f}s")

        if duration <= 0:
            return []

        # Determine target fps: aim for max_frames total, minimum 1 frame
        fps = min(max_frames / duration, 10.0) if duration > 0 else 1.0
        fps = max(fps, 1.0)  # at least 1 fps for short clips

        out_dir = tmp_dir / "frames"
        out_dir.mkdir()
        subprocess.run(
            ["ffmpeg", "-i", str(video_path), "-vf", f"fps={fps}",
             "-q:v", "2", str(out_dir / "frame_%04d.jpg"), "-y"],
            capture_output=True, timeout=180
        )

        frames = sorted(out_dir.glob("frame_*.jpg"))
        logger.info(f"Extracted {len(frames)} frames from video")
        return [f.read_bytes() for f in frames]
    except subprocess.TimeoutExpired:
        logger.error("ffmpeg timed out extracting frames")
        return []
    except Exception as e:
        logger.error(f"Frame extraction failed: {e}")
        return []
    finally:
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)


@server.list_tools()
async def handle_list_tools():
    return [
        Tool(
            name="fetch_moment_by_timescope",
            description="按时间范围查询朋友圈动态，从设备实时拉取",
            inputSchema={
                "type": "object",
                "properties": {
                    "from": {
                        "type": "integer",
                        "description": "起始时间戳(毫秒)，必填",
                    },
                    "to": {
                        "type": "integer",
                        "description": "结束时间戳(毫秒)，默认当前时间",
                    },
                    "device_id": {
                        "type": "string",
                        "description": "设备序列号，不填则使用第一台设备",
                    },
                },
                "required": ["from"],
            },
        ),
        Tool(
            name="fetch_latest_moment",
            description="获取最新的朋友圈动态，从设备实时拉取",
            inputSchema={
                "type": "object",
                "properties": {
                    "device_id": {
                        "type": "string",
                        "description": "设备序列号，不填则使用第一台设备",
                    },
                },
            },
        ),
        Tool(
            name="force_refresh_moments",
            description="强制刷新好友圈数据（建议每次拉取前调用一次，确保数据是最新的）",
            inputSchema={
                "type": "object",
                "properties": {
                    "device_id": {
                        "type": "string",
                        "description": "设备序列号，不填则使用第一台设备",
                    },
                },
            },
        ),
        Tool(
            name="get_images_by_moment_id",
            description="根据朋友圈动态ID查询图片列表",
            inputSchema={
                "type": "object",
                "properties": {
                    "moment_id": {
                        "type": "string",
                        "description": "朋友圈动态ID(momentId)，必填",
                    },
                    "device_id": {
                        "type": "string",
                        "description": "设备序列号，不填则使用第一台设备",
                    },
                },
                "required": ["moment_id"],
            },
        ),
        Tool(
            name="get_video_as_images_by_moment_id",
            description="根据朋友圈动态ID下载视频并逐帧提取为图片返回",
            inputSchema={
                "type": "object",
                "properties": {
                    "moment_id": {
                        "type": "string",
                        "description": "朋友圈动态ID(momentId)，必填",
                    },
                    "max_frames": {
                        "type": "integer",
                        "description": "最大帧数，默认20",
                    },
                    "device_id": {
                        "type": "string",
                        "description": "设备序列号，不填则使用第一台设备",
                    },
                },
                "required": ["moment_id"],
            },
        ),
        Tool(
            name="get_comments_by_moment_id",
            description="根据朋友圈动态ID查询评论列表（含评论人、回复关系等）",
            inputSchema={
                "type": "object",
                "properties": {
                    "moment_id": {
                        "type": "string",
                        "description": "朋友圈动态ID(momentId)，必填",
                    },
                    "device_id": {
                        "type": "string",
                        "description": "设备序列号，不填则使用第一台设备",
                    },
                },
                "required": ["moment_id"],
            },
        ),
    ]


@server.call_tool()
async def handle_call_tool(name: str, arguments: dict):
    moments = _fetch_and_parse(arguments.get("device_id"))

    if name == "fetch_moment_by_timescope":
        from_ts = arguments["from"]
        to_ts = arguments.get("to", int(time.time() * 1000))
        result = [
            m for m in moments
            if m.get("createTime") and from_ts <= m["createTime"] <= to_ts
        ]
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(
            sorted(result, key=lambda x: x["createTime"], reverse=True),
            ensure_ascii=False, indent=2
        ))])

    if name == "fetch_latest_moment":
        moments.sort(key=lambda x: x.get("createTime", 0) or 0, reverse=True)
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(
            moments[:50], ensure_ascii=False, indent=2
        ))])
    
    if name == "force_refresh_moments":
        flush_moment(arguments.get("device_id"))
        return CallToolResult(content=[TextContent(type="text", text="好友圈数据已刷新")])

    if name == "get_images_by_moment_id":
        moment_id = arguments["moment_id"]
        matched = [m for m in moments if m.get("momentId") == moment_id]
        if not matched:
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(
                {"error": f"未找到 momentId={moment_id}"}, ensure_ascii=False, indent=2
            ))])

        moment = matched[0]
        resource = moment.get("resource")
        content_raw = moment.get("content")

        # Collect image keys from resource field
        resource_keys: list[str] = []
        if resource and resource != "null":
            if isinstance(resource, str) and resource.startswith("{"):
                try:
                    r = json.loads(resource)
                    if r.get("picKey"):
                        resource_keys.append(r["picKey"])
                except json.JSONDecodeError:
                    pass
            else:
                for p in (resource.split(",") if isinstance(resource, str) else [resource]):
                    p = p.strip()
                    if p:
                        resource_keys.append(p)

        # Collect download URLs from content JSON
        url_to_key: dict[str, str] = {}  # url -> key
        if content_raw and isinstance(content_raw, str) and content_raw.startswith("{"):
            try:
                c = json.loads(content_raw)
                for field in ("resource", "source"):
                    obj = c.get(field) or {}
                    if obj.get("downloadUrl"):
                        url_to_key[obj["downloadUrl"]] = obj.get("key", "")
            except json.JSONDecodeError:
                pass

        # Build image list: prefer URL-key mapping, fallback to resource-only
        all_keys = list(dict.fromkeys(resource_keys))  # dedup preserving order
        images_meta = []
        urls_to_fetch = []
        for k in all_keys:
            # find URL for this key
            url = next((u for u, v in url_to_key.items() if v == k), None)
            images_meta.append({"key": k, "url": url, "type": "image"})
            if url:
                urls_to_fetch.append(url)

        # Fetch images with URLs in parallel
        image_data_list = await asyncio.gather(*[
            _fetch_image_http(u) for u in urls_to_fetch
        ]) if urls_to_fetch else []

        # Build response
        url_idx = 0
        result_content = [TextContent(type="text", text=json.dumps(
            {"momentId": moment_id, "total": len(images_meta), "images": images_meta},
            ensure_ascii=False, indent=2
        ))]

        for meta in images_meta:
            if meta["url"] and url_idx < len(image_data_list) and image_data_list[url_idx]:
                data = image_data_list[url_idx]
                ext = meta["key"].rsplit(".", 1)[-1]
                mime = f"image/{'png' if ext == 'png' else 'jpeg' if ext in ('jpg', 'jpeg') else 'webp'}"
                result_content.append(ImageContent(type="image", data=base64.b64encode(data).decode(), mimeType=mime))
                url_idx += 1

        return CallToolResult(content=result_content)

    if name == "get_video_as_images_by_moment_id":
        moment_id = arguments["moment_id"]
        matched = [m for m in moments if m.get("momentId") == moment_id]
        if not matched:
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(
                {"error": f"未找到 momentId={moment_id}"}, ensure_ascii=False, indent=2
            ))])

        moment = matched[0]
        content_raw = moment.get("content")

        # Parse content JSON to find source.downloadUrl (video URL)
        video_url = None
        video_key = ""
        if content_raw and isinstance(content_raw, str) and content_raw.startswith("{"):
            try:
                c = json.loads(content_raw)
                src = c.get("source") or {}
                video_url = src.get("downloadUrl")
                video_key = src.get("key", "")
            except json.JSONDecodeError:
                pass

        if not video_url:
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(
                {"error": "未找到视频下载链接，该动态可能不含视频"}, ensure_ascii=False, indent=2
            ))])

        max_frames = arguments.get("max_frames", 20)
        logger.info(f"Downloading video from {video_url}")

        video_data = await _fetch_image_http(video_url)
        if not video_data:
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(
                {"error": "视频下载失败"}, ensure_ascii=False, indent=2
            ))])

        frames = await asyncio.to_thread(_extract_frames, video_data, max_frames)
        if not frames:
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(
                {"error": "视频帧提取失败或视频为空"}, ensure_ascii=False, indent=2
            ))])

        result_content = [TextContent(type="text", text=json.dumps(
            {"momentId": moment_id, "videoKey": video_key, "total_frames": len(frames)},
            ensure_ascii=False, indent=2
        ))]
        for data in frames:
            result_content.append(ImageContent(
                type="image", data=base64.b64encode(data).decode(), mimeType="image/jpeg"
            ))

        return CallToolResult(content=result_content)

    if name == "get_comments_by_moment_id":
        moment_id = arguments["moment_id"]
        all_comments = _fetch_comments(arguments.get("device_id"))
        result = [
            c for c in all_comments
            if c.get("momentId") == moment_id
        ]
        result.sort(key=lambda x: x.get("createTime", 0) or 0)
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(
            result, ensure_ascii=False, indent=2
        ))])

    raise ValueError(f"Unknown tool: {name}")


async def main():
    async with mcp.server.stdio.stdio_server() as (read, write):
        await server.run(
            read, write,
            InitializationOptions(
                server_name="moment-server",
                server_version="1.0.0",
                capabilities=ServerCapabilities(),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
