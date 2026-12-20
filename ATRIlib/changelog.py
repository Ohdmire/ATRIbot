import asyncio
import logging
import io
import re

from ATRIlib.API.PPYapiv2 import get_changelog_list,get_lazer_changelog,get_stable_changelog,get_tachyon_changelog
import markdown
from ATRIlib.Config import path_config

import aiofiles
from collections import defaultdict
from ATRIlib.API.deepseek import MEDIA_BLOCK_PATTERN, batch_translate

from ATRIlib.DRAW.draw_changelog import html_to_image

changelog_result_path = path_config.changelog_result_path

_WRAPPER_TAG_PATTERN = re.compile(r"</?(?:p|div|center|a|br)\b[^>]*>", re.IGNORECASE)
_MULTILINE_MEDIA_OPEN_PATTERN = re.compile(r"<(video|picture|figure)\b[^>]*>", re.IGNORECASE)
_FENCE_PATTERN = re.compile(r"^\s*(`{3,}|~{3,})")


def _is_standalone_media_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped or not MEDIA_BLOCK_PATTERN.search(stripped):
        return False
    remainder = MEDIA_BLOCK_PATTERN.sub("", stripped)
    remainder = _WRAPPER_TAG_PATTERN.sub("", remainder)
    return not remainder.strip()


def split_message_segments(message: str) -> list[tuple[str, str]]:
    """
    将 changelog 的 message 按原有顺序拆分为 ("text", content) 和 ("media", content) 片段，
    确保图片/视频等媒体只展示一次，且每段文本的中英文紧邻排布。
    """
    segments: list[tuple[str, str]] = []
    current_type: str | None = None
    current_lines: list[str] = []

    def flush() -> None:
        nonlocal current_type, current_lines
        content = "\n".join(current_lines).strip()
        if content and current_type:
            if segments and segments[-1][0] == current_type:
                segments[-1] = (current_type, f"{segments[-1][1]}\n\n{content}")
            else:
                segments.append((current_type, content))
        current_type = None
        current_lines = []

    lines = message.splitlines()
    in_fence = False
    fence_char = ""
    fence_len = 0
    multiline_media_tag: str | None = None
    multiline_media_lines: list[str] = []

    for line in lines:
        if multiline_media_tag is not None:
            multiline_media_lines.append(line)
            if re.search(rf"</{multiline_media_tag}\s*>", line, re.IGNORECASE):
                flush()
                media_block = "\n".join(multiline_media_lines).strip()
                if media_block:
                    if segments and segments[-1][0] == "media":
                        segments[-1] = ("media", f"{segments[-1][1]}\n\n{media_block}")
                    else:
                        segments.append(("media", media_block))
                multiline_media_tag = None
                multiline_media_lines = []
            continue

        fence_match = _FENCE_PATTERN.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            if current_type != "text":
                flush()
                current_type = "text"
            current_lines.append(line)
            continue

        if in_fence:
            if current_type != "text":
                flush()
                current_type = "text"
            current_lines.append(line)
            continue

        if not line.strip():
            if current_type is not None:
                current_lines.append("")
            continue

        open_match = _MULTILINE_MEDIA_OPEN_PATTERN.search(line)
        if open_match:
            tag = open_match.group(1).lower()
            has_close = bool(re.search(rf"</{tag}\s*>", line, re.IGNORECASE))
            if not has_close:
                before = _WRAPPER_TAG_PATTERN.sub("", line[: open_match.start()]).strip()
                if not before:
                    flush()
                    multiline_media_tag = tag
                    multiline_media_lines = [line]
                    continue

        if _is_standalone_media_line(line):
            if current_type != "media":
                flush()
                current_type = "media"
            current_lines.append(line.strip())
        else:
            if current_type != "text":
                flush()
                current_type = "text"
            current_lines.append(line)

    if multiline_media_lines:
        flush()
        media_block = "\n".join(multiline_media_lines).strip()
        if media_block:
            segments.append(("media", media_block))

    flush()
    return segments


async def format_changelog_entries_markdown(changelog_entries):
    # 首先按category分组，但保持原始顺序
    category_groups = defaultdict(list)
    # 同时保留所有条目的原始顺序
    all_entries_in_order = []

    for entry in changelog_entries:
        category_groups[entry["category"]].append(entry)
        all_entries_in_order.append(entry)

    # 收集所有需要翻译的文本（按照原始顺序），并将 message 拆分为文本/媒体片段
    all_titles = []
    all_message_segments = []
    message_segment_keys = []  # 记录 (entry_id, seg_idx)
    entry_segments_map = {}

    for entry in all_entries_in_order:
        all_titles.append(entry["title"])
        if entry.get("message"):
            segments = split_message_segments(entry["message"])
            entry_segments_map[id(entry)] = segments
            for seg_idx, (seg_type, seg_content) in enumerate(segments):
                if seg_type == "text":
                    all_message_segments.append(seg_content)
                    message_segment_keys.append((id(entry), seg_idx))

    # 批量翻译（保持原始顺序）
    translated_titles = await batch_translate(all_titles)
    translated_segments_list = (
        await batch_translate(all_message_segments) if all_message_segments else []
    )

    # 创建翻译结果映射表
    title_translation_map = {
        id(entry): translated_titles[idx]
        for idx, entry in enumerate(all_entries_in_order)
    }
    segment_translation_map = {
        key: translated_segments_list[idx]
        for idx, key in enumerate(message_segment_keys)
    }

    # 重建翻译后的条目（按分类排序）
    html_parts = []
    for category in sorted(category_groups.keys(), key=lambda x: x.lower()):
        entries = category_groups[category]
        html_parts.append(markdown.markdown(f"## {category}", extensions=['extra']))

        for entry in entries:
            title_trans = title_translation_map[id(entry)]

            # 添加类型前缀
            prefix = "+ " if entry["type"] == "add" else ""

            # 处理major条目
            original_title = entry["title"]
            if entry["major"]:
                title_display = f"<span style='color: #f2c000; font-weight: bold'>{title_trans}</span>"
                orig_title_div = f"<div style='font-size: 0.8em; color: #998848'>{original_title}</div>"
            else:
                title_display = f"<span style='color: #ffffff; font-weight: bold'>{title_trans}</span>"
                orig_title_div = f"<div style='font-size: 0.8em; color: #aaaaaa'>{original_title}</div>"

            # 构建条目头部
            title_md = f"### {prefix}{title_display}<br/>{orig_title_div}"
            html_parts.append(markdown.markdown(title_md, extensions=['extra']))

            # 添加消息内容（媒体只渲染一次，每段文本中英文紧邻）
            segments = entry_segments_map.get(id(entry))
            if segments:
                msg_blocks = []
                for seg_idx, (seg_type, seg_content) in enumerate(segments):
                    if seg_type == "media":
                        media_html = markdown.markdown(seg_content, extensions=['extra'])
                        msg_blocks.append(f'<div class="changelog-media">{media_html}</div>')
                    else:
                        zh_text = segment_translation_map.get((id(entry), seg_idx), "").strip()
                        en_html = markdown.markdown(seg_content, extensions=['extra'])
                        if zh_text and zh_text != seg_content.strip():
                            zh_html = markdown.markdown(zh_text, extensions=['extra'])
                            msg_blocks.append(
                                '<div class="changelog-bilingual">'
                                f'<div class="changelog-zh">{zh_html}</div>'
                                f'<div class="changelog-en">{en_html}</div>'
                                '</div>'
                            )
                        else:
                            msg_blocks.append(
                                '<div class="changelog-bilingual">'
                                f'<div class="changelog-en">{en_html}</div>'
                                '</div>'
                            )
                html_parts.append(
                    f'<div class="changelog-message">{"".join(msg_blocks)}</div>'
                )

    return "\n".join(html_parts)

async def get_changelog_status(stream_name):

    stream_name = stream_name.strip().lower()

    stream_handlers = {
        "stable": get_stable_changelog,
        "lazer": get_lazer_changelog,
        "tachyon": get_tachyon_changelog
    }

    result = await stream_handlers.get(stream_name, get_lazer_changelog)()
    return result

async def calculate_changelog_draw(stream_name,index,cache):

    result = await get_changelog_status(stream_name)

    builds = result['builds']

    version = f"{builds[index - 1]['update_stream']['name']}-{builds[index - 1]['display_version']}"

    # 判断是否已经有渲染过的文件有则直接返回
    cache_file = changelog_result_path / f"{version}.jpg"
    if cache_file.exists() and cache:
        async with aiofiles.open(cache_file, "rb") as f:
            logging.info(f"返回changelog缓存: {cache_file}")
            img_data = await f.read()
            # 转换为BytesIO并记录大小
            img_byte_arr = io.BytesIO(img_data)
            img_byte_arr.seek(0)

            image_size = img_byte_arr.getbuffer().nbytes
            logging.info(f"图片大小: {image_size / 1024 / 1024:.2f} MB")

            return img_byte_arr
    else:
        html_result = await format_changelog_entries_markdown(builds[index - 1]['changelog_entries'])
        result = await html_to_image(version, html_result)
        return result
