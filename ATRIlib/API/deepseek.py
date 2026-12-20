import asyncio
import logging
import re
from typing import List

from openai import OpenAI

from ATRIlib.Config.config import deepseek_key, translate_prompt

try:
    client = OpenAI(api_key=deepseek_key, base_url="https://api.deepseek.com")
except:
    pass


def translate(mycontent):
    response = client.chat.completions.create(
        model="deepseek-v4-flash",
        messages=[
            {
                "role": "system",
                "content": "You are a helpful translator. Translate the user's markdown text into Chinese. Keep markdown style.",
            },
            {"role": "user", "content": translate_prompt + mycontent},
        ],
        stream=False,
    )

    return response.choices[0].message.content.strip()


def translate_with_prompt(mycontent: str, system_prompt: str, user_prefix: str = "") -> str:
    response = client.chat.completions.create(
        model="deepseek-v4-pro",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prefix + mycontent},
        ],
        stream=False,
    )

    return response.choices[0].message.content.strip()


async def async_translate(text: str) -> str:
    """
    异步翻译函数（将同步调用包装为异步）
    """

    def sync_translate():
        response = client.chat.completions.create(
            model="deepseek-chat",
            messages=[
                {
                    "role": "system",
                    "content": """你是一个专业的翻译助手，你将翻译一个名为osu!的音乐节奏游戏的更新日志，游戏一共有4个模式
    osu!
    osu!taiko
    osu!catch
    osu!mania
保持原文不翻译。stable/lazer/tachyon为游戏发布版本，请保持原文。如果遇到markdown格式，保持markdown格式不变。
beatmap翻译为谱面
Ranked play翻译为排位模式
daily challenge翻译为每日挑战
段落之间用'---SEP---'分隔，请你严格按照此分隔。
并且使用pangu格式""",
                },
                {"role": "user", "content": text},
            ],
            stream=False,
        )
        return response.choices[0].message.content

    # 将同步函数放到单独的线程中执行
    return await asyncio.to_thread(sync_translate)


# 最大单次翻译的字符数 (根据API限制调整)
MAX_BATCH_SIZE = 2000
# 每个翻译批次的最大条目数
MAX_BATCH_ITEMS = 4


# 匹配 Markdown 图片（含带外层链接的图片）及 HTML 媒体标签/块
_MD_URL_PATTERN = r"(?:<[^>]+>|[^()\s]+(?:\([^()]*\)[^()\s]*)*)(?:\s+(?:\"[^\"]*\"|'[^']*'))?"
_MD_IMAGE_PATTERN = rf"!\[[^\]]*\]\({_MD_URL_PATTERN}\)"
_MD_LINKED_IMAGE_PATTERN = rf"\[\s*{_MD_IMAGE_PATTERN}\s*\]\({_MD_URL_PATTERN}\)"

MEDIA_BLOCK_PATTERN = re.compile(
    rf"{_MD_LINKED_IMAGE_PATTERN}"
    rf"|{_MD_IMAGE_PATTERN}"
    rf"|<video\b[^>]*>.*?</video>"
    rf"|<picture\b[^>]*>.*?</picture>"
    rf"|<figure\b[^>]*>.*?</figure>"
    rf"|<a\b[^>]*>\s*<img\b[^>]*/?>\s*</a>"
    rf"|</?(?:img|video|source|picture)\b[^>]*>",
    re.IGNORECASE | re.DOTALL,
)


def strip_media(text: str) -> str:
    """移除文本中的 Markdown 图片与 HTML 媒体标签，保留纯文本内容。"""
    cleaned = MEDIA_BLOCK_PATTERN.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


async def batch_translate(texts: List[str]) -> List[str]:
    """
    批量翻译文本，自动打包和拆分，处理媒体标签（删除图片/视频等媒体后翻译剩余内容）
    """
    if not texts:
        return []

    # 预处理：删除媒体标签并记录原始索引和文本
    processed_texts = []

    for i, text in enumerate(texts):
        if not text.strip():
            continue
        # 删除所有图片、视频等媒体标签
        cleaned_text = strip_media(text)
        if cleaned_text:  # 只有删除标签后仍有内容才处理
            processed_texts.append((i, cleaned_text))

    # 按大小分组打包
    batches = []
    current_batch = []
    current_size = 0

    for i, text in processed_texts:
        text_size = len(text)
        if (
            current_size + text_size > MAX_BATCH_SIZE
            or len(current_batch) >= MAX_BATCH_ITEMS
        ):
            batches.append(current_batch)
            current_batch = []
            current_size = 0

        current_batch.append((i, text))
        current_size += text_size

    if current_batch:
        batches.append(current_batch)

    # 执行批量翻译
    translated_texts = [""] * len(texts)

    # 处理空文本
    for i, text in enumerate(texts):
        if not text.strip():
            translated_texts[i] = ""

    logging.info(f"待翻译批次: {batches}")

    for batch in batches:
        batch_indices = [item[0] for item in batch]
        batch_texts = [item[1] for item in batch]
        batch_text = "\n---SEP---\n".join(batch_texts)

        try:
            response = await async_translate(batch_text)

            # 分割逻辑
            sep_pattern = re.compile(r"\n*---SEP---\n*", re.IGNORECASE)
            batch_results = re.split(sep_pattern, response or "")
            batch_results = [res.strip() for res in batch_results if res.strip()]

            # 确保结果数量匹配
            if len(batch_results) != len(batch_texts):
                logging.warning(
                    f"分割结果数量不匹配: 预期 {len(batch_texts)} 得到 {len(batch_results)}\n{batch_texts} -- {batch_results}"
                )
                if len(batch_results) < len(batch_texts):
                    batch_results += [""] * (len(batch_texts) - len(batch_results))
                else:
                    batch_results = batch_results[: len(batch_texts)]

            logging.info(f"翻译结果: {batch_results}")

            # 写入最终结果
            for idx, result in zip(batch_indices, batch_results):
                translated_texts[idx] = strip_media(result)

        except Exception as e:
            logging.error(f"翻译失败: {e}")
            # 失败时回退到原文（不含媒体标签的版本）
            for idx, orig_cleaned in batch:
                translated_texts[idx] = orig_cleaned

    return translated_texts
