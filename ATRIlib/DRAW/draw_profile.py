import hashlib
import logging
import math
import os

from bs4 import BeautifulSoup
from PIL import Image

from ATRIlib.Config import path_config
from ATRIlib.Config.config import debug
from ATRIlib.DRAW.html_renderer import render_html_to_jpeg
from ATRIlib.TOOLS.Download import download_resource_async

Image.MAX_IMAGE_PIXELS = None
KEEP_PROFILE_HTML = debug

profile_result_path = path_config.profile_result_path


async def process_html(html_string):
    """
    处理HTML，下载资源并更新链接为相对路径
    """
    soup = BeautifulSoup(html_string, "html.parser")
    resources_to_download = []
    resources_to_update = []

    # 确保资源目录存在
    resource_dir = profile_result_path / "resources"
    resource_dir.mkdir(parents=True, exist_ok=True)

    # 收集所有需要处理的资源
    for tag in soup.find_all(["img", "link", "script", "svg"]):
        if tag.name in ["img", "svg"]:
            src = tag.get("src") or tag.get("data")
            if src and src.startswith(("http://", "https://")):
                resources_to_update.append(
                    (src, tag, "src" if tag.name == "img" else "data")
                )
        elif tag.name == "link" and tag.get("rel") == ["stylesheet"]:
            href = tag.get("href")
            if href and href.startswith(("http://", "https://")):
                resources_to_update.append((href, tag, "href"))
        elif tag.name == "script" and tag.get("src"):
            src = tag.get("src")
            if src and src.startswith(("http://", "https://")):
                resources_to_update.append((src, tag, "src"))

    # 处理 proportional-container
    for span in soup.find_all("span", class_="proportional-container"):
        if "data-src" in span.attrs:
            del span["data-src"]

    # 清空所有外部链接 href，避免生成无效链接注解
    for link in soup.find_all(
        "a", href=lambda href: href and href.startswith(("http://", "https://"))
    ):
        del link["href"]

    # 检查本地是否已有资源，如果没有则添加到下载列表
    for url, tag, attr in resources_to_update:
        filename = hashlib.md5(url.encode()).hexdigest() + ".bin"
        local_path = resource_dir / filename

        if not local_path.exists():
            resources_to_download.append((url, tag, attr))
        else:
            # 如果本地已有资源，直接更新链接
            tag[attr] = f"resources/{filename}"
            logging.info(f"使用本地资源: {url} -> resources/{filename}")

    # 只下载不存在的资源
    if resources_to_download:
        results = await download_resource_async(resources_to_download)

        # 更新HTML的链接
        for (url, tag, attr), (_, content, file_type) in zip(
            resources_to_download, results
        ):
            if content:
                logging.info(f"处理新下载的资源: {url}, 文件类型: {file_type}")

                if file_type == "svg":
                    # SVG 可能会动态更新，不缓存到本地
                    try:
                        svg_content = content.decode("utf-8")
                        svg_soup = BeautifulSoup(svg_content, "html.parser")
                        svg_tag = svg_soup.find("svg")
                        if svg_tag:
                            # 保存原始 img 标签的属性
                            original_attrs = dict(tag.attrs)
                            # 将原来的 img 标签替换�� svg 标签
                            tag.name = "svg"
                            # 合并原始属性和 SVG 属性，保留 img 的样式
                            tag.attrs.update(svg_tag.attrs)
                            # 确保保留原始的 class 和 style 属性
                            for attr_name in ("class", "style"):
                                if attr_name in original_attrs:
                                    tag[attr_name] = original_attrs[attr_name]
                            for stale_attr in ("src", "data", "loading", "alt"):
                                tag.attrs.pop(stale_attr, None)
                            # 添加 SVG 内容
                            tag.clear()
                            tag.extend(svg_tag.contents)
                        else:
                            tag.decompose()
                    except Exception as e:
                        logging.warning(f"处理SVG时出错: {str(e)}")
                        tag.decompose()
                else:
                    # 其他资源的处理
                    filename = hashlib.md5(url.encode()).hexdigest() + ".bin"
                    local_path = resource_dir / filename

                    with open(local_path, "wb") as f:
                        f.write(content)

                    tag[attr] = f"resources/{filename}"
                    logging.info(f"更新链接: {url} -> resources/{filename}")
            else:
                logging.warning(f"无法下载: {url}")
                if tag.name == "img":
                    tag_classes = tag.get("class") or []
                    parent = tag.parent
                    parent_classes = (
                        parent.get("class") or []
                        if getattr(parent, "name", None) == "div"
                        else []
                    )
                    if "imagemap__image" in tag_classes and "imagemap" in parent_classes:
                        parent.decompose()
                    elif (
                        "profile-header__avatar" in tag_classes
                        and "profile-header__avatar-wrap" in parent_classes
                    ):
                        parent.decompose()
                    else:
                        tag.decompose()
                else:
                    tag.decompose()

    return str(soup)


async def html_to_image(
    html_string, max_body_width=1000, avatar_url=None, username=None, user_id=None
):
    """
    将HTML字符串渲染成图片，写入文件，然后返回BytesIO对象
    """
    # 添加头像和用户名
    avatar_html = ""
    if avatar_url:
        avatar_html = (
            '<div class="profile-header__avatar-wrap">'
            f'<img class="profile-header__avatar" src="{avatar_url}">'
            "</div>"
        )
    username_html = (
        f'<div class="profile-header__user-name">{username}</div>'
        if username
        else ""
    )

    # 添加分割线
    divider_html = (
        '<hr style="border: 0; height: 1px; background: #ffffff; margin: 20px 0;">'
    )

    content_html = await process_html(
        f"{avatar_html}{username_html}{divider_html}{html_string}"
    )

    # 添加CSS样式
    css = f"""
    <style>
        *, *::before, *::after {{
            box-sizing: border-box;
        }}
        body {{
            font-family: 'Noto Sans CJK', "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            font-size: 18px;
            line-height: 1.5;
            max-width: {max_body_width}px;
            margin: 0 auto;
            padding: 20px;
            color: white;
            background-color: #5c6570;
            overflow-wrap: anywhere;
        }}
        .profile-header__avatar-wrap {{
            display: flex;
            justify-content: center;
            align-items: center;
            margin-bottom: 20px;
        }}
        .profile-header__avatar {{
            width: 200px;
            height: 200px;
            border-radius: 50%;
            object-fit: cover;
        }}
        .profile-header__user-name {{
            color: #FFB6C1;
            font-weight: bold;
            text-align: center;
            font-size: 32px;
            margin-bottom: 20px;
        }}

        img, svg {{
            max-width: 100%;
            height: auto;
            vertical-align: middle;
        }}

        .bbcode {{
            --list-style-position: outside;
            --list-padding-left: 20px;
            text-align: left;
            line-height: 1.5;
            overflow-wrap: anywhere;
        }}
        .bbcode--normal-line-height {{
            line-height: inherit;
        }}

        a[rel="nofollow"],
        .bbcode a {{
            color: #90EE90;
            text-decoration: none;
        }}
        .bbcode a.user-name {{
            color: #FFB6C1;
            font-weight: bold;
        }}

        .bbcode-spoilerbox__link,
        .bbcode .bbcode-spoilerbox__link {{
            display: inline-block;
            max-width: 100%;
            text-align: left;
            overflow-wrap: anywhere;
            font-weight: bold;
            color: #66ccff;
            text-decoration: none;
        }}
        .bbcode-spoilerbox__link::before,
        .bbcode .bbcode-spoilerbox__link::before {{
            content: "↴";
            display: inline-block;
            margin-right: 5px;
            font-size: 1.2em;
            line-height: 1;
        }}
        .bbcode-spoilerbox__body {{
            margin-left: 10px;
            padding: 10px;
            border-left: 2px solid #66ccff;
            margin-top: 5px;
        }}

        .imagemap {{
            position: relative;
            overflow: hidden;
            display: inline-block;
            max-width: 100%;
            vertical-align: middle;
        }}
        .imagemap__image {{
            display: block;
            max-width: 100%;
            height: auto;
        }}
        .imagemap__link {{
            display: block;
            position: absolute;
        }}

        .bbcode h2,
        .bbcode h4 {{
            font-style: normal;
            font-weight: bold;
        }}
        .bbcode h2 {{
            font-size: 1.5em;
            color: #a8d8ff;
            margin: 10px 0 6px 0;
        }}

        .bbcode blockquote {{
            font-size: inherit;
            margin: 10px 0;
            padding: 0 0 0 20px;
            border-left: 2px solid rgba(255, 255, 255, 0.6);
            color: #e2e8f0;
        }}
        .bbcode blockquote h4 {{
            font-size: inherit;
            color: #ffffff;
            margin: 0 0 10px 0;
        }}
        .bbcode blockquote blockquote {{
            font-size: 0.9em;
            border-left: none;
        }}
        .bbcode blockquote blockquote h4 {{
            color: inherit;
        }}
        .bbcode blockquote blockquote blockquote blockquote blockquote {{
            padding-left: 0;
            font-size: 1em;
        }}

        .bbcode code {{
            background-color: #394146;
            border-radius: 4px;
            padding: 1px 4px;
        }}
        .bbcode pre {{
            background-color: #394146;
            border: none;
            border-radius: 4px;
            color: inherit;
            padding: 10px;
            font-size: inherit;
            white-space: pre-wrap;
            overflow-wrap: anywhere;
        }}

        .bbcode ol,
        .bbcode ul {{
            list-style-position: var(--list-style-position);
            padding-left: var(--list-padding-left);
        }}
        .bbcode .unordered {{
            list-style-type: disc;
        }}
        .bbcode__list-title {{
            list-style: none;
            margin: 0;
            padding-left: 0;
        }}

        .spoiler {{
            background-color: #000 !important;
            color: #fff !important;
        }}

        /* Wells */
        .well {{
            min-height: 20px;
            padding: 19px;
            margin-bottom: 20px;
            background-color: #394146;
            border: 1px solid #4a5258;
            border-radius: 4px;
            box-shadow: inset 0 1px 1px rgba(0, 0, 0, .05);
            color: #ffffff;
        }}
        .well blockquote {{
            border-color: rgba(255, 255, 255, 0.15);
        }}
        .well-lg {{
            padding: 24px;
            border-radius: 6px;
        }}
        .well-sm {{
            padding: 9px;
            border-radius: 3px;
        }}

        .bbcode__align-centre {{
            --list-style-position: inside;
            --list-padding-left: 0;
            text-align: center;
        }}
        .bbcode__align-left {{
            --list-style-position: outside;
            --list-padding-left: 20px;
            text-align: left;
        }}
        .bbcode__align-right {{
            --list-style-position: inside;
            --list-padding-left: 0;
            text-align: right;
        }}

        /* 兼容旧缓存HTML的 .proportional-container 样式 */
        .proportional-container {{
            max-width: 100%;
            display: inline-block;
            vertical-align: top;
        }}
        .proportional-container__height {{
            display: block;
            position: relative;
            max-width: {max_body_width}px;
            margin: 0 auto;
            overflow: hidden;
        }}
        .proportional-container__content {{
            position: absolute;
            top: 0;
            left: 0;
            width: 100%;
            height: 100%;
            max-width: 100%;
            max-height: 100%;
            object-fit: contain;
        }}
        .proportional-container img,
        .proportional-container svg {{
            max-width: 100%;
            max-height: 100%;
            width: auto;
            height: auto;
            object-fit: contain;
        }}
    </style>
    """

    # 将CSS、头像、用户名和分割线插入到HTML内容中，并添加<html>标签
    html_with_css = f"<html><head>{css}</head><body>{content_html}</body></html>"

    # 将HTML内容写入临时文件
    temp_html_path = profile_result_path / f"{user_id}_temp.html"
    with open(temp_html_path, "w", encoding="utf-8") as f:
        f.write(html_with_css)

    img_byte_arr = render_html_to_jpeg(
        html_with_css,
        width=max_body_width,
        base_url=temp_html_path.parent,
        quality=95,
    )

    if KEEP_PROFILE_HTML:
        logging.info(f"保留profile调试HTML: {temp_html_path}")
    else:
        os.remove(temp_html_path)
    # 不再删除resources目录中的文件
    # for file in (profile_result_path / 'resources').glob('*'):
    #     os.remove(file)
    return img_byte_arr


async def draw_profile(html_content, avatar_url, username, user_id):
    result = await html_to_image(
        html_content,
        max_body_width=1000,
        avatar_url=avatar_url,
        username=username,
        user_id=user_id,
    )
    return result
