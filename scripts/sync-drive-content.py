#!/usr/bin/env python3
"""
Sync published Google Docs and downloadable PDFs/images from Elevated Notary Services'
shared Google Drive folder (via the read-only Apps Script feed) into:
  - Client/Data/DriveBlogData.g.cs
  - Client/wwwroot/downloads/*
  - Client/wwwroot/images/drive/*.webp
  - scripts/drive-routes.json
  - Client/wwwroot/sitemap.xml
"""
import base64
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

BASE_URL = "https://elevatednotaryservs.com"
REPO_ROOT = Path(__file__).resolve().parent.parent
DRIVE_DATA_CS = REPO_ROOT / "Client" / "Data" / "DriveBlogData.g.cs"
DRIVE_ROUTES_JSON = REPO_ROOT / "scripts" / "drive-routes.json"
DOWNLOADS_DIR = REPO_ROOT / "Client" / "wwwroot" / "downloads"
DRIVE_IMAGES_DIR = REPO_ROOT / "Client" / "wwwroot" / "images" / "drive"
SITEMAP_PATH = REPO_ROOT / "Client" / "wwwroot" / "sitemap.xml"

BASE_STATIC_ROUTES = [
    ("/", "1.0", "weekly"),
    ("/title-lender-solutions", "0.9", "monthly"),
    ("/services", "0.9", "monthly"),
    ("/request-signing", "0.9", "monthly"),
    ("/notary-partners", "0.8", "monthly"),
    ("/about", "0.8", "monthly"),
    ("/faqs", "0.8", "monthly"),
    ("/contact", "0.8", "monthly"),
    ("/privacy", "0.4", "yearly"),
    ("/terms", "0.4", "yearly"),
    ("/resources", "0.9", "weekly"),
]

BUILTIN_ARTICLE_SLUGS = [
    "notarial-certificates-and-risks",
    "trusted-notary-signing-agent-cleveland-tn",
    "tennessee-notary-ethics-integrity",
    "notary-role-faq",
    "ron-for-title-companies-tennessee",
    "mobile-notary-vs-remote-online-notary",
    "title-escrow-closing-readiness-checklist",
    "estate-planning-poa-signing-guide-tennessee",
]


def cs_str(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "")
        .replace("\n", " ")
    )
    return f'"{escaped}"'


def slugify(text: str) -> str:
    s = text.lower().strip()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    s = s.strip("-")
    return s or "article"


def clean_filename(name: str) -> str:
    stem, ext = os.path.splitext(name)
    clean_stem = slugify(stem)
    return f"{clean_stem}{ext.lower()}"


def format_month_year(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.strftime("%B %d, %Y")
    except Exception:
        return datetime.utcnow().strftime("%B %d, %Y")


def parse_doc(doc: dict) -> dict:
    blocks = doc.get("blocks", [])
    meta = {}
    body_blocks = []
    in_meta = True

    meta_keys = {
        "title": "title",
        "slug": "slug",
        "url slug": "slug",
        "category": "category",
        "seo title": "seo_title",
        "meta description": "meta_description",
        "keywords": "keywords",
        "excerpt": "excerpt",
        "subtitle": "subtitle",
        "published date": "published_date",
        "read time": "read_time",
    }

    heading_values = {
        "HEADING_1", "HEADING_2", "HEADING_3", "HEADING_4",
        "HEADING1", "HEADING2", "HEADING3", "HEADING4",
        "Heading 1", "Heading 2", "Heading 3", "Heading 4",
        "TITLE", "SUBTITLE", "Title", "Subtitle",
    }

    for b in blocks:
        btype = b.get("type", "p")
        heading = b.get("heading", "NORMAL")
        text = (b.get("text") or "").strip()
        if not text:
            continue

        if in_meta and btype == "p" and heading not in heading_values:
            if text in ("---", "***", "___"):
                in_meta = False
                continue
            m = re.match(r"^([A-Za-z ]{2,24}):\s*(.+)$", text)
            if m and m.group(1).strip().lower() in meta_keys:
                key = meta_keys[m.group(1).strip().lower()]
                meta[key] = m.group(2).strip()
                continue
            else:
                in_meta = False

        if heading in heading_values:
            in_meta = False
        body_blocks.append(b)

    title = meta.get("title") or doc.get("name", "Untitled Article")
    slug = slugify(meta.get("slug") or title)
    category = meta.get("category") or "Notary Resources"
    subtitle = meta.get("subtitle") or ""
    seo_title = meta.get("seo_title") or f"{title} | Elevated Notary Services"
    meta_description = meta.get("meta_description") or ""
    keywords = meta.get("keywords") or ""
    published_date = meta.get("published_date") or format_month_year(doc.get("updatedAt", ""))

    sections = []
    cur_heading = ""
    cur_paras = []
    cur_bullets = []

    def flush_section():
        if cur_paras or cur_bullets:
            sections.append({
                "heading": cur_heading or title,
                "paragraphs": list(cur_paras),
                "bullets": list(cur_bullets),
            })

    for b in body_blocks:
        btype = b.get("type", "p")
        heading = b.get("heading", "NORMAL")
        text = (b.get("text") or "").strip()
        content = (b.get("html") or text).strip()
        if btype == "li":
            cur_bullets.append(content)
        elif heading in heading_values:
            flush_section()
            cur_heading = content
            cur_paras = []
            cur_bullets = []
        else:
            cur_paras.append(content)

    flush_section()

    if not sections:
        sections.append({
            "heading": title,
            "paragraphs": [meta.get("excerpt") or subtitle or title],
            "bullets": [],
        })

    word_count = sum(
        len(re.sub(r"<[^>]+>", "", p).split())
        for s in sections
        for p in ([s["heading"]] + s["paragraphs"] + s["bullets"])
    )
    read_mins = max(2, round(word_count / 180))
    read_time = meta.get("read_time") or f"{read_mins} min read"

    first_para = next((re.sub(r"<[^>]+>", "", p) for s in sections for p in s["paragraphs"]), title)
    excerpt = meta.get("excerpt") or (first_para[:200].rstrip() + ("..." if len(first_para) > 200 else ""))
    if not meta_description:
        meta_description = excerpt

    return {
        "drive_id": doc.get("id", ""),
        "slug": slug,
        "title": title,
        "subtitle": subtitle,
        "category": category,
        "read_time": read_time,
        "published_date": published_date,
        "is_new": True,
        "excerpt": excerpt,
        "seo_title": seo_title,
        "meta_description": meta_description,
        "keywords": keywords,
        "sections": sections,
    }


def sync_files(files: list) -> list:
    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    DRIVE_IMAGES_DIR.mkdir(parents=True, exist_ok=True)

    keep_downloads = set()
    keep_images = set()
    downloads = []

    for f in files:
        name = f.get("name", "file")
        b64 = f.get("base64", "")
        if not b64:
            continue
        raw = base64.b64decode(b64)
        ext = os.path.splitext(name)[1].lower()
        updated = format_month_year(f.get("updatedAt", ""))

        if ext in (".png", ".jpg", ".jpeg", ".webp"):
            stem = slugify(os.path.splitext(name)[0])
            out_name = f"{stem}.webp"
            out_path = DRIVE_IMAGES_DIR / out_name
            try:
                from PIL import Image
                import io
                im = Image.open(io.BytesIO(raw)).convert("RGB")
                im.save(out_path, "WEBP", quality=84, method=6)
            except Exception:
                out_name = clean_filename(name)
                out_path = DRIVE_IMAGES_DIR / out_name
                out_path.write_bytes(raw)
            keep_images.add(out_name)
        else:
            out_name = clean_filename(name)
            out_path = DOWNLOADS_DIR / out_name
            out_path.write_bytes(raw)
            keep_downloads.add(out_name)
            display_title = os.path.splitext(name)[0].replace("-", " ").replace("_", " ").strip()
            file_type = ext.lstrip(".").upper() or "FILE"
            downloads.append({
                "file_name": out_name,
                "title": display_title,
                "url": f"/downloads/{out_name}",
                "file_type": file_type,
                "updated_date": updated,
            })

    for existing in DOWNLOADS_DIR.iterdir():
        if existing.is_file() and existing.name not in keep_downloads:
            existing.unlink()
    for existing in DRIVE_IMAGES_DIR.iterdir():
        if existing.is_file() and existing.name not in keep_images:
            existing.unlink()

    return downloads


def write_cs(articles: list, downloads: list) -> None:
    lines = [
        "// <auto-generated>",
        "// Generated by scripts/sync-drive-content.py from Elevated Notary Services Google Drive.",
        "// Do not edit manually; changes will be overwritten on the next Drive sync.",
        "// </auto-generated>",
        "namespace ElevatedNotaryServices.Client.Data;",
        "",
        "public sealed record DriveDownload(",
        "    string FileName,",
        "    string Title,",
        "    string Url,",
        "    string FileType,",
        "    string UpdatedDate",
        ");",
        "",
        "public static class DriveBlogData",
        "{",
    ]

    if not articles:
        lines.append("    public static readonly BlogArticle[] Articles = Array.Empty<BlogArticle>();")
    else:
        lines.append("    public static readonly BlogArticle[] Articles =")
        lines.append("    {")
        for idx, a in enumerate(articles):
            lines.append("        new(")
            lines.append(f"            Slug: {cs_str(a['slug'])},")
            lines.append(f"            Title: {cs_str(a['title'])},")
            lines.append(f"            Subtitle: {cs_str(a['subtitle'])},")
            lines.append(f"            Category: {cs_str(a['category'])},")
            lines.append(f"            ReadTime: {cs_str(a['read_time'])},")
            lines.append(f"            PublishedDate: {cs_str(a['published_date'])},")
            lines.append(f"            IsNew: {'true' if a['is_new'] else 'false'},")
            lines.append(f"            Excerpt: {cs_str(a['excerpt'])},")
            lines.append("            Sections: new[]")
            lines.append("            {")
            for s_idx, sec in enumerate(a["sections"]):
                lines.append("                new ArticleSection(")
                lines.append(f"                    {cs_str(sec['heading'])},")
                lines.append("                    new[]")
                lines.append("                    {")
                for p_idx, p in enumerate(sec["paragraphs"]):
                    comma = "," if p_idx < len(sec["paragraphs"]) - 1 else ""
                    lines.append(f"                        {cs_str(p)}{comma}")
                lines.append("                    }" + ("," if sec["bullets"] else ""))
                if sec["bullets"]:
                    lines.append("                    new[]")
                    lines.append("                    {")
                    for b_idx, b in enumerate(sec["bullets"]):
                        comma = "," if b_idx < len(sec["bullets"]) - 1 else ""
                        lines.append(f"                        {cs_str(b)}{comma}")
                    lines.append("                    }")
                sec_comma = "," if s_idx < len(a["sections"]) - 1 else ""
                lines.append(f"                ){sec_comma}")
            lines.append("            },")
            lines.append(f"            SeoTitle: {cs_str(a['seo_title'])},")
            lines.append(f"            MetaDescription: {cs_str(a['meta_description'])},")
            lines.append(f"            Keywords: {cs_str(a['keywords'])},")
            lines.append("            IsDriveSynced: true")
            art_comma = "," if idx < len(articles) - 1 else ""
            lines.append(f"        ){art_comma}")
        lines.append("    };")

    lines.append("")
    if not downloads:
        lines.append("    public static readonly DriveDownload[] Downloads = Array.Empty<DriveDownload>();")
    else:
        lines.append("    public static readonly DriveDownload[] Downloads =")
        lines.append("    {")
        for idx, d in enumerate(downloads):
            comma = "," if idx < len(downloads) - 1 else ""
            lines.append(
                f"        new({cs_str(d['file_name'])}, {cs_str(d['title'])}, {cs_str(d['url'])}, {cs_str(d['file_type'])}, {cs_str(d['updated_date'])}){comma}"
            )
        lines.append("    };")

    lines.append("}")
    DRIVE_DATA_CS.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_routes_and_sitemap(articles: list) -> None:
    drive_routes = {}
    for a in articles:
        drive_routes[f"resources/{a['slug']}"] = {
            "title": a["seo_title"],
            "description": a["meta_description"],
        }
    DRIVE_ROUTES_JSON.write_text(json.dumps(drive_routes, indent=2) + "\n", encoding="utf-8")

    # Build sitemap.xml
    sitemap_lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for path, prio, freq in BASE_STATIC_ROUTES:
        sitemap_lines.extend([
            "  <url>",
            f"    <loc>{BASE_URL}{path}</loc>",
            f"    <changefreq>{freq}</changefreq>",
            f"    <priority>{prio}</priority>",
            "  </url>",
        ])

    seen_slugs = set()
    for a in articles:
        seen_slugs.add(a["slug"].lower())
        sitemap_lines.extend([
            "  <url>",
            f"    <loc>{BASE_URL}/resources/{a['slug']}</loc>",
            "    <changefreq>monthly</changefreq>",
            "    <priority>0.7</priority>",
            "  </url>",
        ])

    for slug in BUILTIN_ARTICLE_SLUGS:
        if slug.lower() not in seen_slugs:
            sitemap_lines.extend([
                "  <url>",
                f"    <loc>{BASE_URL}/resources/{slug}</loc>",
                "    <changefreq>monthly</changefreq>",
                "    <priority>0.7</priority>",
                "  </url>",
            ])

    sitemap_lines.append("</urlset>")
    SITEMAP_PATH.write_text("\n".join(sitemap_lines) + "\n", encoding="utf-8")


def main() -> int:
    sync_url = os.environ.get("GDRIVE_SYNC_URL", "").strip()
    sync_secret = os.environ.get("GDRIVE_SYNC_SECRET", "").strip()
    if not sync_url or not sync_secret:
        print("Missing GDRIVE_SYNC_URL or GDRIVE_SYNC_SECRET environment variables.", file=sys.stderr)
        return 1

    sep = "&" if "?" in sync_url else "?"
    full_url = f"{sync_url}{sep}secret={urllib.parse.quote(sync_secret)}"
    req = urllib.request.Request(full_url, headers={"User-Agent": "JBDigitalDriveSync/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    if not payload.get("ok"):
        print(f"Drive sync feed returned error: {payload}", file=sys.stderr)
        return 1

    articles = [parse_doc(doc) for doc in payload.get("articles", [])]
    # Deduplicate by slug if two docs accidentally share a slug (keep most recently updated)
    by_slug = {}
    for a in articles:
        by_slug[a["slug"]] = a
    articles = list(by_slug.values())

    downloads = sync_files(payload.get("files", []))
    write_cs(articles, downloads)
    write_routes_and_sitemap(articles)

    print(f"Synced {len(articles)} Drive article(s) and {len(downloads)} downloadable file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
