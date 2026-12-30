#!/usr/bin/env python3
"""
묘책 칼럼 사이트 빌더

  python build.py            → 정식 빌드. '승인'된 글 중 안전검사를 통과한 글만 _site/ 에 만들어요.
  python build.py --preview  → 시안 빌드. 모든 글을 '시안' 표시와 함께 만들어요. 검색엔진 차단.
  python build.py --check    → 글마다 발행 가능한지, 안 되면 왜 안 되는지 알려줘요.
  python build.py --today 2026-10-25 → 그날 기준으로 예약 발행을 미리 돌려 봐요 (확인용)

필요한 것: pip install markdown jinja2 pyyaml
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import re
import shutil
import sys
from pathlib import Path
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl

import markdown
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).parent
CONTENT = ROOT / "content" / "columns"
TEMPLATES = ROOT / "templates"
STATIC = ROOT / "static"
OUT = ROOT / "_site"

# 이 표시가 글 어디에든 남아 있으면 발행하지 않아요.
#   [감수 자료 대기], [실제 고민 수집 대기], [상품 링크 대기] … 처럼 '대기'로 끝나는 자리 표시
PLACEHOLDER_RE = re.compile(r"\[[^\[\]\n]{0,30}대기\]")
MID_CTA_MARK = "[[상품버튼]]"
BUBBLE_RE = re.compile(r"\[\[(?P<who>[^\[\]|]+)\|(?P<formal>[^\[\]|]+)\|(?P<casual>[^\[\]|]+)\]\]")
TONES = ("formal", "casual")
SAJU_MARK = "[[사주해석]]"
SAJU_MAX_LINES = 4   # 「사주로 보면」은 항상 3~4줄 이내 (사장님 규칙)
CONCERN_MAX = 40     # 「이런 고민이 실제로 올라왔어요」 말풍선 한 개 — 360px 휴대폰에서 2줄 안쪽
SEO_TITLE_MAX = 30   # 검색 결과에 뜨는 제목은 30자 이내 (2026-10-05 확정)

# 쓰면 안 되는 말 — 발행을 막지는 않고 '확인해 보세요' 경고만 띄워요.
#   사연 인용이나 과거 일을 묘사한 문장도 걸리기 때문에, 사람이 보고 판단해요.
WARN_RE = re.compile(
    r"반드시|무조건|100%|확실히|틀림없이|절대로? ?(돌아|안 ?돼|성공)|액운|저주|흉살|큰일 ?(나|납)"
    r"|평생 ?(혼자|외롭|안 ?돼)|헤어질 운명|끝났어요|가망 ?없|찾아가(세요|보세요)|계속 연락|부계정|몰래"
)


# 「사주로 보면」에 쓰지 않는 사주 용어 (docs/review-guide.md 기준 2) — 경고만
JARGON_RE = re.compile(r"비견|겁재|식신|편재|정재|편관|정관|편인|정인|비겁|식상|재성|관성|인성|일간|일지|월지|대운|세운|월운|용신|신살|격국|공망|원진|천간")


def seo_title(col: dict) -> str:
    """검색 결과용 제목: seo_title이 있으면 그것, 없으면 원래 제목"""
    return str(col.get("seo_title") or col.get("title") or "").strip()


def saju_lines(col: dict) -> list:
    """frontmatter의 saju: (줄 목록 또는 한 덩어리 글) → 줄 목록. 비어 있으면 []"""
    v = col.get("saju")
    if not v:
        return []
    if isinstance(v, str):
        return [ln.strip() for ln in v.strip().splitlines() if ln.strip()]
    return [str(ln).strip() for ln in v if str(ln).strip()]
APPROVED = "승인"


# ─────────────────────────── 읽기 ───────────────────────────

def load_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def read_column(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8")
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n(.*)$", raw, re.S)
    if not m:
        raise ValueError(f"{path.name}: 맨 위 --- 머리말(frontmatter)이 없어요.")
    meta = yaml.safe_load(m.group(1)) or {}
    meta["body_md"] = m.group(2).strip()
    meta["file"] = path.name
    meta.setdefault("slug", path.stem)
    meta.setdefault("concerns", [])
    meta.setdefault("faq", [])
    for key in ("date", "updated"):
        v = meta.get(key)
        if isinstance(v, str) and v:
            meta[key] = dt.date.fromisoformat(v)
    meta["updated"] = meta.get("updated") or meta.get("date")
    return meta


# ─────────────────────────── 예약 발행 ───────────────────────────
KST = dt.timezone(dt.timedelta(hours=9))


def today_kst() -> dt.date:
    return dt.datetime.now(KST).date()


def as_date(v):
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(str(v)) if v else None


def schedule_columns(columns: list[dict], site: dict) -> dict | None:
    """예약 발행 날짜를 글마다 매겨요 (c["publish_on"]). launch_date가 비어 있으면 예약 발행을 쓰지 않아요(None).

    - publish_order 순서대로 하루(publish_every_days)에 한 칸씩. 칸은 승인 여부와 상관없이 고정이라,
      어떤 글이 제 날까지 승인되지 않으면 그날은 비고, 승인되는 날 바로 올라가요.
    - 순서에 없는 글은 목록 뒤에 이어 붙어요(작성일 → 주소 순).
    - 글 머리말의 publish_on 날짜가 있으면 그 날짜가 우선이에요.
    """
    launch = as_date(site.get("launch_date"))
    if not launch:
        return None
    every = int(site.get("publish_every_days") or 1)
    by_slug = {c["slug"]: c for c in columns}
    order = [by_slug[s] for s in (site.get("publish_order") or []) if s in by_slug]
    rest = sorted((c for c in columns if c not in order), key=lambda c: (c.get("date") or dt.date.max, c["slug"]))
    slot = 0
    for c in order + rest:
        fixed = as_date(c.get("publish_on"))
        if fixed:
            c["publish_on"] = fixed
        else:
            c["publish_on"] = launch + dt.timedelta(days=slot * every)
            slot += 1
    unknown = [s for s in (site.get("publish_order") or []) if s not in by_slug]
    return {"launch": launch, "every": every, "unknown": unknown}


# ─────────────────────────── 안전검사 ───────────────────────────

def all_strings(x) -> list[str]:
    """설정 안의 모든 글자를 꺼내요 (빈자리 검사용)."""
    if isinstance(x, str):
        return [x]
    if isinstance(x, dict):
        return [t for v in x.values() for t in all_strings(v)]
    if isinstance(x, list):
        return [t for v in x for t in all_strings(v)]
    return []


def publish_problems(col: dict, products: dict, categories: dict, characters: dict) -> list[str]:
    """발행하면 안 되는 이유 목록. 비어 있으면 발행 가능."""
    p: list[str] = []
    if col.get("status") != APPROVED:
        p.append(f"상태가 '{col.get('status', '없음')}' — '{APPROVED}'된 글만 발행해요")
    if col.get("category") not in categories:
        p.append(f"분류(category) '{col.get('category')}'가 site.yml에 없어요")
    prod = products.get(col.get("product") or "")
    if not prod:
        p.append("연결 상품(product)이 없어요 — 칼럼마다 상품을 하나 정해야 해요")
    elif not (prod.get("url") or "").strip():
        p.append(f"상품 '{prod.get('name')}' 링크가 비어 있어요 (products.yml)")
    if prod:
        for ph in sorted(set(PLACEHOLDER_RE.findall("\n".join(all_strings(prod))))):
            if ph != "[상품 링크 대기]":
                p.append(f"상품 '{prod.get('name')}'에 아직 채우지 않은 자리: {ph}")
    concerns = col.get("concerns") or []
    if not concerns:
        p.append("실제 고민(concerns)이 없어요 — 글감은 실제 댓글·DM·커뮤니티 글에서 가져와요")
    for i, c in enumerate(concerns, 1):
        if not (c or {}).get("source"):
            p.append(f"고민 {i}번에 출처(source)가 없어요")
    char_key = col.get("character")
    if char_key:
        ch = characters.get(char_key)
        if not ch:
            p.append(f"답하는 캐릭터 '{char_key}'가 characters.yml에 없어요")
        else:
            if ch.get("tone") not in TONES:
                p.append(f"캐릭터 '{ch.get('name')}' 말투(존댓말/반말)가 정해지지 않았어요 (characters.yml)")
    for field in ("title", "summary", "description", "date", "reviewer"):
        if not col.get(field):
            p.append(f"'{field}' 항목이 비어 있어요")
    texts = [col.get("body_md", ""), str(col.get("summary", "")), str(col.get("description", ""))]
    texts += [f"{f.get('q', '')} {f.get('a', '')}" for f in col.get("faq") or []]
    texts += [str((c or {}).get("text", "")) for c in concerns]
    texts += [str(a) for a in col.get("audience") or []]
    texts += all_strings(col.get("situations")) + all_strings(col.get("cover_say"))
    texts += [f"{s.get('label', '')} {s.get('text', '')}" for s in col.get("steps") or []]
    joined = "\n".join(texts)
    saju = saju_lines(col)
    if SAJU_MARK in joined and not saju:
        p.append("사주 해석 자리가 비어 있어요 [감수 자료 대기] — 해석 기준 문서가 오기 전엔 발행 안 해요")
    if saju and len(saju) > SAJU_MAX_LINES:
        p.append(f"「사주로 보면」이 {len(saju)}줄이에요 — {SAJU_MAX_LINES}줄 이내로 줄여야 해요")
    for ph in sorted(set(PLACEHOLDER_RE.findall(joined))):
        p.append(f"아직 채우지 않은 자리: {ph}")
    st = seo_title(col)
    if st and len(st) > SEO_TITLE_MAX:
        p.append(f"검색용 제목이 {len(st)}자예요 — {SEO_TITLE_MAX}자 이내로 seo_title을 적어 주세요")
    return p


def warn_words(col: dict) -> list[str]:
    """발행은 막지 않는 경고: 단정·겁주기·집착 조장 말이 들어 있는지"""
    texts = [col.get("body_md", ""), str(col.get("summary", ""))]
    texts += [f"{f.get('q', '')} {f.get('a', '')}" for f in col.get("faq") or []]
    texts += saju_lines(col) + all_strings(col.get("situations")) + all_strings(col.get("cover_say"))
    out = []
    for line in saju_lines(col):
        for m in JARGON_RE.finditer(line):
            out.append(f"사주 용어 '{m.group(0)}' — 「사주로 보면」에는 쉬운 말로 (docs/review-guide.md 기준 2)")
    for c in col.get("concerns") or []:   # 실제 고민은 휴대폰에서 2줄 이내 (2026-10-07) — 원문에서 후킹 부분만 잘라 '…'로
        t = str((c or {}).get("text", ""))
        if len(t) > CONCERN_MAX:
            out.append(f"실제 고민이 {len(t)}자예요 — 휴대폰에서 2줄을 넘을 수 있어요(약 {CONCERN_MAX}자 이내): {t[:20]}…")
    # 강의 Part 4 Ch03-03 p.8 「발행 전 체크 5개」 중 「구체적 수치·출처」 (2026-11-14) — 막지는 않고 알려만 줘요.
    # 출처는 글 주제에 맞는 공공·학술 자료일 때만. 지어낸 출처·숫자는 절대 금지.
    outside = [u for u in re.findall(r"\]\((https?://[^)\s]+)\)", col.get("body_md", "")) if "myocheck.kr" not in u]
    if not outside:
        out.append("바깥 출처 링크가 0개예요 — 글 주제에 맞는 공공·학술 자료가 있으면 1개 이상 붙여 주세요(없으면 그대로 둬요, 지어내기 금지)")
    for line in "\n".join(texts).splitlines():
        for m in WARN_RE.finditer(line):
            s = max(0, m.start() - 15)
            out.append(f"'{m.group(0)}' — …{line[s:m.end() + 15].strip()}…")
    return out


# ─────────────────────────── 버튼 추적 ───────────────────────────

def tracked_url(url: str, *, position: str, slug: str, product_key: str) -> str:
    """상품 링크에 추적 태그(UTM)를 붙여요. 어느 글의 어느 버튼에서 왔는지 남아요."""
    if not url:
        return "#"
    parts = urlparse(url)
    q = dict(parse_qsl(parts.query))
    q.update({
        "utm_source": "myocheck_column",
        "utm_medium": position,          # cta_mid / cta_toc / cta_sticky / rail
        "utm_campaign": slug,            # 어느 칼럼인지
        "utm_content": product_key,      # 어느 상품 버튼인지
    })
    return urlunparse(parts._replace(query=urlencode(q)))


# ─────────────────────────── 본문 변환 ───────────────────────────

def render_body(col: dict, env: Environment, ctx: dict) -> str:
    from markdown.extensions.toc import slugify_unicode
    md = markdown.Markdown(extensions=["extra", "sane_lists", "toc"],
                           extension_configs={"toc": {"permalink": False, "slugify": slugify_unicode}})
    body = col["body_md"]

    saju = saju_lines(col)
    if saju:
        saju_html = env.get_template("partials/saju.html").render(lines=saju, **ctx)
    else:
        saju_html = env.get_template("partials/saju_pending.html").render(**ctx)
    mid_html = env.get_template("partials/cta.html").render(position="cta_mid", **ctx)

    # 표시를 임시 토큰으로 바꿔 두었다가, 마크다운 변환 뒤에 블록으로 교체
    body = body.replace(SAJU_MARK, "\n\nMYOSAJUTOKEN\n\n")
    bubbles = []
    def _bub(m):
        bubbles.append(m.groupdict())
        return f"\n\nMYOBUBBLE{len(bubbles) - 1}TOKEN\n\n"
    body = BUBBLE_RE.sub(_bub, body)
    if MID_CTA_MARK in body:
        body = body.replace(MID_CTA_MARK, "\n\nMYOCTATOKEN\n\n", 1).replace(MID_CTA_MARK, "")
    else:
        # 표시가 없으면 소제목(##) 가운데쯤에 자동으로 넣어요
        heads = [m.start() for m in re.finditer(r"^## ", body, re.M)]
        if len(heads) >= 2:
            at = heads[len(heads) // 2]
            body = body[:at] + "\n\nMYOCTATOKEN\n\n" + body[at:]
        else:
            body = body + "\n\nMYOCTATOKEN\n"
    out = md.convert(body)
    col["toc"] = md.toc_tokens
    out = out.replace("<p>MYOSAJUTOKEN</p>", saju_html).replace("<p>MYOCTATOKEN</p>", mid_html)
    say = env.get_template("partials/say.html")
    for i, b in enumerate(bubbles):
        out = out.replace(f"<p>MYOBUBBLE{i}TOKEN</p>", say.render(**ctx, formal=b["formal"].strip(), casual=b["casual"].strip()))
    return out


def plain(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()


def human_concerns(concerns) -> list:
    """화면에 보이는 고민 — 사람이 직접 쓴 글만 (2026-10-26 사장님: 검색어(구글 자동완성·검색)는 고민이 아니라 화면에서 뺌.
    글 파일의 concerns에는 그대로 남겨 둠 — 글감 출처 기록·발행 안전검사용)"""
    return [c for c in (concerns or []) if "구글" not in str((c or {}).get("source", ""))]


def concern_label(source) -> str:
    """고민 인용 아래 출처 글자 (2026-10-26 사장님: 구글 자동완성·검색은 빼고 「익명」만)"""
    src = str(source or "").strip()
    if not src or "구글" in src:
        return "익명"
    return "익명 · " + src


# ─────────────────────────── 구조화 데이터 (AI·검색엔진용 설명표) ───────────────────────────

def org_node(site) -> dict:
    """운영사 정보 — 푸터에 보이는 값과 똑같이 (보이는 정보만 넣는다는 원칙)"""
    op = site.get("operator") or {}
    node = {
        "@type": "Organization",
        "@id": site["main_site"].rstrip("/") + "/#org",
        "name": site.get("brand_full") or site["brand"],
        "alternateName": [site["brand"], "묘책사주", "MYO:CHECK", "myocheck"],
        "url": site["main_site"],
        "logo": site["base_url"] + "/static/img/logo.png",
    }
    if site.get("channels"):   # 푸터·칼럼 원칙 페이지에 보이는 공식 채널 = 같은 브랜드라고 알려 줌
        node["sameAs"] = [c["url"] for c in site["channels"]]
    if site.get("brand_definition"):   # 칼럼 원칙 페이지에 화면으로도 보여요
        node["description"] = site["brand_definition"]
    if op.get("legal_name"):
        node["legalName"] = op["legal_name"]
    if op.get("address"):
        node["address"] = {"@type": "PostalAddress", "streetAddress": op["address"], "addressCountry": "KR"}
    if op.get("phone"):
        node["telephone"] = op["phone"]
    if op.get("email"):
        node["email"] = op["email"]
    return node


def reviewer_jsonld(site) -> str:
    """검수자 소개 — about 화면에 보이는 값만 넣어요 (ready: true일 때만 쓰임)"""
    rv = site.get("reviewer") or {}
    if not rv.get("name"):
        return ""
    person = {"@context": "https://schema.org", "@type": "Person", "@id": site["base_url"] + "/about/#reviewer",
              "name": rv["name"], "url": site["base_url"] + "/about/#reviewer",
              "worksFor": {"@id": site["main_site"].rstrip("/") + "/#org"}}
    if rv.get("role"):
        person["jobTitle"] = rv["role"]
    if rv.get("photo"):
        person["image"] = site["base_url"] + "/static/img/" + rv["photo"]
    desc = " ".join(str(rv[k]) for k in ("saju_study", "work") if rv.get(k))
    if desc:
        person["description"] = desc
    if rv.get("credentials"):
        person["hasCredential"] = {"@type": "EducationalOccupationalCredential", "name": str(rv["credentials"])}
    links = [l["url"] for l in (rv.get("links") or []) if isinstance(l, dict) and l.get("url")]
    if links:
        person["sameAs"] = links
    ad = rv.get("advisor") or {}
    if ad.get("name"):   # 사주 자문 — 자격은 이 사람 것만 이 사람에게 붙여요
        adv = {"@type": "Person", "@id": site["base_url"] + "/about/#advisor", "name": ad["name"],
               "url": site["base_url"] + "/about/#advisor", "worksFor": person["worksFor"]}
        if ad.get("role"):
            adv["jobTitle"] = ad["role"]
        if ad.get("work"):
            adv["description"] = str(ad["work"])
        if ad.get("credentials"):
            adv["hasCredential"] = {"@type": "EducationalOccupationalCredential", "name": str(ad["credentials"])}
        person.pop("@context")
        return json.dumps({"@context": "https://schema.org", "@graph": [person, adv]}, ensure_ascii=False).replace("</", "<\\/")
    return json.dumps(person, ensure_ascii=False).replace("</", "<\\/")


def jsonld_for_column(col, site, cat, canonical) -> str:
    org = org_node(site)
    page = {"@type": "WebPage", "@id": canonical, "url": canonical, "name": seo_title(col), "inLanguage": "ko-KR"}
    if col.get("reviewer"):
        page["reviewedBy"] = {"@type": "Person", "name": str(col["reviewer"])}
        rv = site.get("reviewer") or {}
        if rv.get("ready") and str(col["reviewer"]) == rv.get("name"):   # 소개 페이지가 공개된 뒤에만 연결
            page["reviewedBy"] = {"@id": site["base_url"] + "/about/#reviewer"}
    if col.get("updated"):
        page["lastReviewed"] = col["updated"].isoformat()
    graph = [
        org,
        page,
        {
            "@type": "Article",
            "headline": col["title"],
            "description": col.get("description", ""),
            "abstract": plain(str(col.get("summary", ""))),
            "datePublished": col["date"].isoformat() if col.get("date") else None,
            "dateModified": col["updated"].isoformat() if col.get("updated") else None,
            "inLanguage": "ko-KR",
            "mainEntityOfPage": {"@id": canonical},
            "articleSection": cat["name"],
            "author": {"@type": "Organization", "name": f"{site['brand']} 편집팀", "url": site["base_url"] + "/about/"},
            "publisher": {"@id": org["@id"]},
        },
        {
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": site["name"], "item": site["base_url"] + "/"},
                {"@type": "ListItem", "position": 2, "name": cat["name"], "item": f"{site['base_url']}/{cat['key']}/"},
                {"@type": "ListItem", "position": 3, "name": seo_title(col), "item": canonical},
            ],
        },
    ]
    if col.get("faq"):
        graph.append({
            "@type": "FAQPage",
            "mainEntity": [
                {"@type": "Question", "name": f["q"],
                 "acceptedAnswer": {"@type": "Answer", "text": plain(markdown.markdown(f["a"]))}}
                for f in col["faq"]
            ],
        })
    data = {"@context": "https://schema.org", "@graph": graph}
    return json.dumps(data, ensure_ascii=False, indent=1, default=str).replace("</", "<\\/")


def jsonld_for_category(cat, items, site, canonical) -> str:
    """분류 페이지 설명표 (2026-11-14): 이 분류의 칼럼 목록(CollectionPage) + 위치(BreadcrumbList). 화면에 보이는 값만."""
    base = site["base_url"]
    graph = [
        {"@type": "CollectionPage", "@id": canonical, "url": canonical, "name": f"{cat['name']} 칼럼",
         "description": cat.get("description") or cat.get("intro", ""), "inLanguage": "ko-KR",
         "isPartOf": {"@type": "WebSite", "name": site["name"], "url": base + "/"},
         "publisher": {"@id": site["main_site"].rstrip("/") + "/#org"},
         "mainEntity": {"@type": "ItemList", "numberOfItems": len(items), "itemListElement": [
             {"@type": "ListItem", "position": i, "url": f"{base}/{c['url_path']}", "name": c["title"]}
             for i, c in enumerate(items, 1)]}},
        {"@type": "BreadcrumbList", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": site["name"], "item": base + "/"},
            {"@type": "ListItem", "position": 2, "name": cat["name"], "item": canonical}]},
    ]
    return json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False, indent=1).replace("</", "<\\/")


# ─────────────────────────── 빌드 ───────────────────────────

def build(preview: bool, today: dt.date | None = None) -> list[dict]:
    site = load_yaml(ROOT / "site.yml")
    today = today or today_kst()
    products = load_yaml(ROOT / "products.yml")
    characters = load_yaml(ROOT / "characters.yml") if (ROOT / "characters.yml").exists() else {}
    categories = {c["key"]: c for c in site["categories"]}
    base = site["base_url"].rstrip("/")
    site["base_url"] = base
    indexable = site.get("allow_indexing") and not preview

    columns = [read_column(p) for p in sorted(CONTENT.glob("*.md")) if not p.name.startswith("_")]
    for c in columns:
        c["problems"] = publish_problems(c, products, categories, characters)
        c["warnings"] = warn_words(c)
    sched = schedule_columns(columns, site)
    if sched is None and site.get("allow_indexing") and not preview:
        # 정식 오픈인데 예약 날짜가 없으면, 승인된 글이 한꺼번에 쏟아져요 → 빌드를 멈추고 지금 공개된 사이트를 그대로 둬요
        sys.exit("⛔ allow_indexing이 true인데 site.yml의 launch_date가 비어 있어요. "
                 "첫 글 발행일을 적어 주세요 (승인된 글이 한꺼번에 나가는 걸 막으려고 빌드를 멈췄어요).")
    for c in columns:
        c["waiting"] = bool(sched) and c["publish_on"] > today   # 승인됐지만 아직 차례가 안 온 글
        if sched and not c["waiting"]:
            # 화면·검색에 보이는 작성일 = 실제로 올라간 날
            c["date"] = max(c.get("date") or c["publish_on"], c["publish_on"])
            c["updated"] = max(c.get("updated") or c["date"], c["date"])
    # merged_into가 있는 글은 다른 글에 합쳐진 글 — 따로 올리지 않고 옛 주소에서 새 글로 넘겨 줘요
    # moved_to가 있는 글은 본 사이트(www)로 이사한 글 — 여기서는 안 올리고 옛 주소에서 새 주소로 넘겨 줘요
    live = [c for c in columns if not c.get("merged_into") and not c.get("moved_to") and (preview or (not c["problems"] and not c["waiting"]))]
    live.sort(key=lambda c: (c.get("date") or dt.date.min), reverse=True)

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    shutil.copytree(STATIC, OUT / "static")
    (OUT / ".nojekyll").write_text("")
    if (STATIC / "favicon.ico").exists():   # 검색 결과 옆 사이트 아이콘 — 검색엔진은 주소 맨 앞의 /favicon.ico를 먼저 찾아요
        shutil.copy(STATIC / "favicon.ico", OUT / "favicon.ico")

    env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html", "xml"]))
    env.filters["concern_label"] = concern_label
    env.filters["human_concerns"] = human_concerns
    env.filters["kdate"] = lambda d: f"{d.year}. {d.month}. {d.day}." if d else ""
    brand_full = site.get("brand_full") or site["name"]
    og_default = f"{base}/static/og/default.jpg"
    common = dict(site=site, categories=site["categories"], preview=preview, indexable=indexable, characters=characters,
                  year=dt.date.today().year, brand_full=brand_full, og_image=og_default,
                  org_jsonld=json.dumps({"@context": "https://schema.org", **org_node(site)}, ensure_ascii=False).replace("</", "<\\/"))

    # 상품 설명 페이지 주소 — 칼럼의 상품 버튼 옆 「자세히」 링크에 써요 (공개된 것만, 시안에선 전부)
    _pp = load_yaml(ROOT / "product_pages.yml") if (ROOT / "product_pages.yml").exists() else {}
    common["textpages"] = {k: {"url": f"{base}/saju/{v['slug']}/", "path": f"saju/{v['slug']}/"}
                           for k, v in (_pp or {}).items() if v and (v.get("ready") or preview)}

    def write(rel: str, text: str):
        path = OUT / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def root_for(rel: str) -> str:
        depth = rel.count("/")
        return "../" * depth if depth else "./"

    urls = []  # (주소, 수정일, 지문)

    # 주제 묶음 — 겹치는 글끼리 서로 잇고, 묶음마다 대표 글을 맨 앞에 둬요
    _tg = json.loads((ROOT / "topic_groups.json").read_text(encoding="utf-8")) if (ROOT / "topic_groups.json").exists() else {}
    topic_of = {s: g for g in _tg.values() for s in g}
    live_by_slug = {c["slug"]: c for c in live}
    # 이사한 글도 「이어서 읽어 보세요」에는 새 주소로 보여 줘요
    moved_by_slug = {c["slug"]: dict(c, cat=categories.get(c.get("category"), {"key": "etc", "name": "기타", "intro": ""}))
                     for c in columns if c.get("moved_to")}

    # 칼럼 페이지 — 서로 연결(함께 볼 글)되므로 주소·분류는 먼저 다 매겨 둔다
    for c in live:
        cat = categories.get(c.get("category"), {"key": "etc", "name": "기타", "intro": ""})
        c["cat"] = cat
        c["url_path"] = f"{cat['key']}/{c['slug']}/"
    for c in live:
        cat = c["cat"]
        prod_key = c.get("product") or ""
        prod = products.get(prod_key, {"name": "[상품 미정]", "button": "상품 보기", "hook": "", "url": ""})
        rel = f"{cat['key']}/{c['slug']}/index.html"
        canonical = f"{base}/{cat['key']}/{c['slug']}/"
        ctx = dict(common, root=root_for(rel), col=c, cat=cat, product=prod, product_key=prod_key,
                   character=characters.get(c.get("character") or ""),
                   tone=(characters.get(c.get("character") or "") or {}).get("tone") if (characters.get(c.get("character") or "") or {}).get("tone") in TONES else "formal",
                   others=[dict(v, key=k, track=tracked_url(v.get("url", ""), position="rail", slug=c["slug"], product_key=k))
                           for k, v in products.items() if k != prod_key and (v.get("url") or preview)] if site.get("show_other_products") else [],
                   read_min=max(1, round(len(plain(markdown.markdown(c["body_md"]))) / 500)),
                   cta_url={pos: tracked_url(prod.get("url", ""), position=pos, slug=c["slug"], product_key=prod_key)
                            for pos in ("cta_mid", "cta_sticky", "cta_toc")})
        # 재회·이별 글 끝의 「재회 가능성 무료로 보기」 칸 (site.yml free_test)
        ft = site.get("free_test") or {}
        ctx["free_test_url"] = (tracked_url(ft.get("url", ""), position="free_end", slug=c["slug"], product_key="free_reunion")
                                if ft.get("url") and c.get("category") in ft.get("categories", []) and c["slug"] not in ft.get("skip", []) else "")
        # 카톡·SNS 공유 미리보기 이미지 — 글 전용(static/og/주소.jpg, scripts/make_og.py로 만듦)이 있으면 그것, 없으면 기본 이미지
        ctx["og_image"] = f"{base}/static/og/{c['slug']}.jpg" if (STATIC / "og" / f"{c['slug']}.jpg").exists() else og_default
        c["body_html"] = render_body(c, env, ctx)
        c["tone"] = ctx["tone"]
        # 「같은 고민, 이어서 읽어 보세요」 — 같은 주제 묶음(topic_groups.json, 첫 칸이 대표 글)을 먼저,
        # 6개가 안 되면 같은 분류의 최신 글로 채워요 (2026-12-21 사장님 「제안대로」)
        group = topic_of.get(c["slug"], [])
        related = [live_by_slug.get(s) or moved_by_slug[s] for s in group if s != c["slug"] and (s in live_by_slug or s in moved_by_slug)]
        related += [o for o in live if o is not c and o not in related and o.get("category") == c.get("category")]
        related = related[:6]
        page = env.get_template("column.html").render(
            **ctx, related=related, canonical=canonical,
            topic_lead=(group[0] if group and group[0] != c["slug"] else ""),
            jsonld=jsonld_for_column(c, site, cat, canonical),
            page_title=f"{seo_title(c)} | {brand_full}", og_title=c["title"], page_desc=c.get("description", ""))
        write(rel, page)
        urls.append((canonical, c.get("updated"), hashlib.sha1(page.encode()).hexdigest()[:12]))

    # 합쳐진 글의 옛 주소 → 새 글로 바로 넘김 (구글은 0초 meta refresh를 영구 이동으로 봐요)
    for c in columns:
        target = live_by_slug.get(c.get("merged_into") or "")
        if c.get("moved_to"):
            target = c
        if not target:
            continue
        old_cat = categories.get(c.get("category"), {"key": "etc"})["key"]
        new_url = c.get("moved_to") or f"{base}/{target['url_path']}"
        why = "이 글은 새 주소로 옮겼어요" if c.get("moved_to") else "이 글로 합쳐졌어요"
        u = html.escape(new_url, quote=True)
        write(f"{old_cat}/{c['slug']}/index.html",
              f'<!doctype html>\n<html lang="ko"><head><meta charset="utf-8">'
              f'<title>{html.escape(target["title"])} | {html.escape(brand_full)}</title>'
              f'<link rel="canonical" href="{u}"><meta http-equiv="refresh" content="0; url={u}">'
              f'<script>location.replace({json.dumps(new_url)} + location.search + location.hash)</script>'
              f'</head><body><p><a href="{u}">{html.escape(target["title"])}</a> — {why}.</p></body></html>\n')

    # 분류 페이지
    for cat in site["categories"]:
        rel = f"{cat['key']}/index.html"
        items = [c for c in live if c.get("category") == cat["key"]]
        canonical = f"{base}/{cat['key']}/"
        write(rel, env.get_template("category.html").render(
            **common, root=root_for(rel), cat=cat, items=items, canonical=canonical,
            noindex_page=not items,   # 글이 0개인 분류는 검색에서 빼요 (빈 페이지는 사이트 점수를 깎아요)
            jsonld=jsonld_for_category(cat, items, site, canonical),
            page_title=f"{cat['name']} 칼럼 | {brand_full}", page_desc=cat.get("description") or cat["intro"]))
        if items:
            urls.append((canonical, max((c["updated"] for c in items if c.get("updated")), default=None), ""))

    # 첫 화면 / 소개 / 404
    write("index.html", env.get_template("index.html").render(
        **common, root="./", items=live, canonical=base + "/",
        page_title=f"{site['name']} — {site['tagline']} | {brand_full}", page_desc=site["description"]))
    urls.insert(0, (base + "/", max((c["updated"] for c in live if c.get("updated")), default=None), ""))
    write("about/index.html", env.get_template("about.html").render(
        **common, root="../", canonical=base + "/about/", about_person_jsonld=reviewer_jsonld(site),
        page_title=f"칼럼 원칙 | {brand_full}", page_desc="묘책 칼럼이 글을 만들고 검수하는 원칙 — 실제 고민에서 글감을 고르는 법, AI를 쓰는 범위, 사람 검수와 승인, 사주 문장 기준, 운영사 정보를 정리했어요."))
    urls.append((base + "/about/", None, ""))
    # 상품 설명 페이지(텍스트판) — /saju/주소/ (GEO 기준서 ④). ready: true일 때만 실제 사이트에, 시안에선 다 보여요
    product_pages = load_yaml(ROOT / "product_pages.yml") if (ROOT / "product_pages.yml").exists() else {}
    live_textpages = {}
    for key, pg in (product_pages or {}).items():
        prod = products.get(key)
        if not prod or not pg or not (pg.get("ready") or preview):
            continue
        rel = f"saju/{pg['slug']}/index.html"
        canonical = f"{base}/saju/{pg['slug']}/"
        mine = [c for c in live if c.get("product") == key]
        voices, seen = [], set()
        for c in mine:
            for v in human_concerns(c.get("concerns")):
                t = str(v.get("text") or "").strip()
                if t and t not in seen and "대기]" not in t:
                    seen.add(t); voices.append({"text": t, "source": concern_label(v.get("source")), "auto": "자동완성" in str(v.get("source") or "")})
        # 사람이 쓴 고민(스레드·댓글)을 먼저, 검색어(자동완성)는 모자랄 때만
        voices = sorted(voices, key=lambda v: v["auto"])[:3]
        faqs = list(pg.get("faq") or []) + [f for f in (prod.get("buy_faq") or []) if f.get("a")]
        character = characters.get(prod.get("character") or "") or {"name": {"isel": "이설"}.get(prod.get("character"), ""), "role": "묘책 궁합 담당"}
        cat_name = {"reunion": "재회", "breakup": "이별 원인", "gunghap": "궁합", "newyear-2027": "2027 신년"}.get(key, "")
        org = org_node(site)
        # 2026-11-14 구글 서치 콘솔 「판매자 목록」 경고 고침:
        #   brand가 운영사(Organization)를 가리켜 「brand 개체 유형이 잘못됨」 → Brand 개체로 / category 값 경고 → 칸을 뺌
        #   후기 별점(aggregateRating·review)·반품·배송 칸은 실제 후기·정해진 정책이 없어서 넣지 않아요 (지어내지 않기)
        prod_node = {"@type": "Product", "@id": canonical + "#product", "name": pg.get("full_name") or prod["name"],
                     "description": pg.get("one_line", ""), "brand": {"@type": "Brand", "name": brand_full}, "url": prod.get("url", ""),
                     "image": f"{base}/{prod['image']}" if prod.get("image") else None}
        if pg.get("price"):
            prod_node["offers"] = {"@type": "Offer", "price": int(pg["price"]), "priceCurrency": "KRW",
                                   "availability": "https://schema.org/InStock", "url": prod.get("url", ""), "seller": {"@id": org["@id"]}}
        prod_node = {k: v for k, v in prod_node.items() if v}
        graph = [org,
                 {"@type": "WebPage", "@id": canonical, "url": canonical, "name": pg.get("full_name") or prod["name"], "inLanguage": "ko-KR",
                  "about": {"@id": prod_node["@id"]}, "dateModified": str(pg.get("reviewed") or "")},
                 prod_node,
                 {"@type": "BreadcrumbList", "itemListElement": [
                     {"@type": "ListItem", "position": 1, "name": site["name"], "item": base + "/"},
                     {"@type": "ListItem", "position": 2, "name": pg.get("full_name") or prod["name"], "item": canonical}]},
                 {"@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": f["q"],
                                                     "acceptedAnswer": {"@type": "Answer", "text": f["a"]}} for f in faqs]}]
        jsonld = json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False, indent=1, default=str).replace("</", "<\\/")
        write(rel, env.get_template("product.html").render(
            **common, root=root_for(rel), canonical=canonical, pg=pg, product=prod, product_key=key, character=character,
            cat_name=cat_name, voices=voices, faqs=faqs, related=mine[:8], jsonld=jsonld,
            cta=tracked_url(prod.get("url", ""), position="textpage", slug="saju-" + pg["slug"], product_key=key),
            page_title=f"{pg.get('full_name') or prod['name']} — 상품 안내 | {brand_full}",
            page_desc=pg.get("one_line", "")[:120]))
        if pg.get("ready"):
            live_textpages[key] = {"url": canonical, "path": f"saju/{pg['slug']}/", "name": pg.get("full_name") or prod["name"],
                                   "one_line": pg.get("one_line", "")}
            urls.append((canonical, pg.get("reviewed"), ""))
    common["textpages"] = live_textpages   # 아래 llms.txt에는 공개된 것만

    write("404.html", env.get_template("404.html").render(
        **common, root="/", canonical=None, noindex_page=True,
        page_title=f"페이지를 찾을 수 없어요 | {brand_full}", page_desc=""))

    # robots.txt / sitemap / llms.txt / 피드 / IndexNow 열쇠
    write("robots.txt", env.get_template("robots.txt").render(**common))
    write("sitemap.xml", env.get_template("sitemap.xml").render(urls=urls))
    write("llms.txt", env.get_template("llms.txt").render(**common, items=live, products=products, ppages=_pp or {}))
    # 피드(RSS)에는 본문 전체를 넣어요 — 네이버 서치어드바이저 권장(2026-10-20). 상대 주소는 전부 절대 주소로 바꿔요
    from urllib.parse import urljoin
    for c in live[:30]:
        page_url = f"{base}/{c['url_path']}"
        full = re.sub(r'(\s(?:src|href))="([^"]*)"', lambda m: f'{m.group(1)}="{urljoin(page_url, m.group(2))}"', c["body_html"])
        # 말풍선: 배포본은 처음부터 한 말투만 들어가요(2026-11-14). 시안엔 두 말투가 다 있어서 → 이 글의 말투 하나만 남기고, 이름 뒤에 「:」
        drop = "t-casual" if c.get("tone", "formal") == "formal" else "t-formal"
        full = re.sub(rf'<span class="{drop}">.*?</span>', "", full, flags=re.S)
        full = re.sub(r'<span class="say-name">(.*?)</span>', r'<b>\1</b>: ', full)
        c["feed_html"] = full.replace("]]>", "]]&gt;")
    write("feed.xml", env.get_template("feed.xml").render(**common, items=live[:30]))
    write("CNAME", base.split("://", 1)[1])
    # 구글 서치 콘솔 소유권 확인 파일 (HTML 파일 방식) — 확인 뒤에도 지우면 안 돼요
    if site.get("google_verify_file"):
        gname = str(site["google_verify_file"]).removesuffix(".html")
        write(f"{gname}.html", f"google-site-verification: {gname}.html")
    if site.get("indexnow_key"):
        write(f"{site['indexnow_key']}.txt", site["indexnow_key"])
    write("published.json", json.dumps(
        {"generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
         "urls": {u: h for u, _, h in urls if h}}, ensure_ascii=False, indent=1))
    build.sched, build.today = sched, today
    return columns


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", action="store_true", help="시안 빌드 (모든 글, 검색 차단)")
    ap.add_argument("--check", action="store_true", help="글마다 발행 가능 여부만 확인")
    ap.add_argument("--today", help="예약 발행을 이 날짜 기준으로 돌려 보기 (예: 2026-10-25)")
    a = ap.parse_args()

    columns = build(preview=a.preview, today=as_date(a.today))
    ok = [c for c in columns if not c["problems"]]
    print(f"\n글 {len(columns)}개 중 발행 가능 {len(ok)}개" + (" (시안 빌드: 전부 '시안'으로 만듦)" if a.preview else ""))
    for c in columns:
        mark = "✅" if not c["problems"] else "⛔"
        print(f"  {mark} {c['file']} — {c.get('title', '')}")
        for prob in c["problems"]:
            print(f"       · {prob}")
        for w in c.get("warnings") or []:
            print(f"       ⚠️ 확인해 보세요: {w}")
    sched = build.sched
    if sched:
        print(f"\n📅 예약 발행 — 첫 글 {sched['launch']}, {sched['every']}일마다 1편 (오늘 {build.today}, 한국 시간)")
        for c in sorted(columns, key=lambda c: (c["publish_on"], c["slug"])):
            if c.get("moved_to"):
                state = f"본 사이트로 이사 → {c['moved_to']} (옛 주소는 새 주소로 넘어가요)"
            elif c.get("merged_into"):
                state = f"합쳐짐 → {c['merged_into']} (옛 주소는 새 글로 넘어가요)"
            elif c["problems"]:
                state = "차례 지남 · 승인되면 바로 올라가요" if c["publish_on"] <= build.today else "아직 발행 못 함 (위 ⛔ 참고)"
            else:
                state = "올라가 있음" if not c["waiting"] else "승인됨 · 대기"
            print(f"  {c['publish_on']}  {c['slug']}  ({state})")
        late = [c for c in columns if c["problems"] and not c.get("merged_into") and not c.get("moved_to") and c["publish_on"] <= build.today]
        if late:
            print(f"  ⚠️ 차례가 지났는데 아직 못 올라간 글이 {len(late)}편이에요. 한꺼번에 승인하면 같은 날 여러 편이 올라가요 —"
                  " 늦은 글은 머리말에 publish_on 날짜를 새로 적어 주세요.")
        for s_ in sched["unknown"]:
            print(f"  ⚠️ publish_order에 있는 '{s_}' 글 파일이 없어요")
    else:
        print("\n📅 예약 발행 꺼짐 (site.yml launch_date 비어 있음) — 승인된 글은 바로 올라가요. 시안 단계에서만 이렇게 둬요.")
    print(f"\n결과물: {OUT}")
    if a.check and len(ok) != len(columns):
        sys.exit(1)


if __name__ == "__main__":
    main()
