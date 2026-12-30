import base64
import html
import json
import os
import re
from typing import Any
from urllib.parse import unquote, urljoin

import httpx
from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

ECOURTS_BASE = (
    os.getenv("ECOURTS_BASE_URL", "https://services.ecourts.gov.in/ecourtindia_v6/").rstrip("/")
    + "/"
)
CAPTCHA_PATH = os.getenv("ECOURTS_CAPTCHA_PATH", "?p=casestatus/getCaptcha")
CNR_SEARCH_PATH = os.getenv("ECOURTS_CNR_PATH", "?p=cnr_status/searchByCNR")
CAUSELIST_PATH = os.getenv("ECOURTS_CAUSELIST_PATH", "?p=cause_list/submitCauseList")
CAUSELIST_PAGE_PATH = os.getenv("ECOURTS_CAUSELIST_PAGE_PATH", "?p=cause_list/")

ECOURTS_DELIMETER_NAME = os.getenv("ECOURTS_DELIMETER_NAME", "delimeter")
ECOURTS_EXTRA_HEADER_NAME = os.getenv("ECOURTS_EXTRA_HEADER_NAME", "eyuriyr756")
ECOURTS_DELIMETER_VALUE = os.getenv("ECOURTS_DELIMETER_VALUE", "zuiertet46")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

CNR_PATTERN = re.compile(r"^[A-Z0-9]{16}$")

app = FastAPI(title="NyaySetu Court API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "https://nyay-setu-23pp.vercel.app",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class CaptchaVerifyRequest(BaseModel):
    cnr: str
    captcha_text: str = Field(..., min_length=3, max_length=12)
    session_cookies: dict[str, str] = Field(default_factory=dict)
    app_token: str = ""


class CauseListRequest(BaseModel):
    state_code: str
    dist_code: str
    court_complex_code: str
    court_no: str  # e.g. "3^55" or "3%5E55"
    causelist_date: str  # DD-MM-YYYY or YYYY-MM-DD (normalized below)
    captcha_text: str = Field(..., min_length=3, max_length=12)
    session_cookies: dict[str, str] = Field(default_factory=dict)
    app_token: str = ""
    cicri: str = "civ"  # "civ" or "cri"
    court_name_txt: str = ""
    est_code: str = ""
    selprevdays: str = "0"
    delimeter_value: str | None = None
    extra_header_name: str | None = None
    extra_header_value: str | None = None


def normalize_cnr(cnr: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9]", "", cnr).upper()
    if not CNR_PATTERN.match(clean):
        raise HTTPException(status_code=400, detail="CNR must be 16 alphanumeric characters.")
    return clean


def normalize_date_dmy(date_str: str) -> str:
    date_str = date_str.strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
        y, m, d = date_str.split("-")
        return f"{d}-{m}-{y}"
    if re.match(r"^\d{2}-\d{2}-\d{4}$", date_str):
        return date_str
    raise HTTPException(status_code=400, detail="Use YYYY-MM-DD or DD-MM-YYYY for date.")


def clean_ecourts_captcha_url(raw_src: str) -> str:
    src = unquote(html.unescape(raw_src)).strip()
    src = re.sub(r'\\+["\']', "", src)
    src = src.replace("\\/", "/").replace("\\\\", "/").replace("\\", "")
    src = src.strip('"').strip("'").strip()

    if src.startswith("http://") or src.startswith("https://"):
        return src

    src = re.sub(r"^/+", "", src)
    src = re.sub(r"^(?:ecourtindia_v6/)+", "", src)
    return urljoin(ECOURTS_BASE, src)


def _decode_json_payload(raw: str) -> tuple[dict[str, Any] | None, str | None]:
    stripped = raw.strip()
    if not (stripped.startswith("{") or stripped.startswith('"')):
        return None, None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, str):
            parsed = json.loads(parsed)
        if isinstance(parsed, dict):
            return parsed, None
    except Exception as exc:
        return None, f"json_parse_error: {exc}"
    return None, None


def build_client(cookies: dict[str, str] | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        cookies=cookies or {},
        headers={
            "User-Agent": USER_AGENT,
            "Referer": ECOURTS_BASE,
        },
        timeout=httpx.Timeout(20.0, connect=10.0),
        follow_redirects=True,
    )


def parse_key_value_tables(html_text: str) -> dict[str, Any]:
    soup = BeautifulSoup(html_text, "html.parser")
    details: dict[str, str] = {}
    history: list[dict[str, str]] = []
    orders: list[dict[str, str]] = []

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue

        headers = [th.get_text(" ", strip=True).lower() for th in rows[0].find_all("th")]
        if any("judge" in h or "hearing" in h or "business" in h for h in headers):
            for tr in rows[1:]:
                cols = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
                if cols:
                    history.append(
                        {headers[i] if i < len(headers) else f"col_{i}": c for i, c in enumerate(cols)}
                    )
            continue

        if any("order" in h or "judgment" in h for h in headers):
            for tr in rows[1:]:
                tds = tr.find_all("td")
                if not tds:
                    continue
                link = tr.find("a", href=True)
                orders.append({
                    "title": " | ".join(td.get_text(" ", strip=True) for td in tds),
                    "pdf_url": urljoin(ECOURTS_BASE, link["href"]) if link else "",
                })
            continue

        for tr in rows:
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if len(cells) >= 2 and cells[0]:
                details[cells[0]] = " ".join(cells[1:])

    return {
        "details": details,
        "history": history,
        "orders": orders,
    }


def parse_cause_list_html(html_text: str) -> list[dict[str, str]]:
    soup = BeautifulSoup(html_text, "html.parser")
    entries: list[dict[str, str]] = []

    for tr in soup.find_all("tr"):
        cols = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        if len(cols) < 2:
            continue
        if cols[0].lower() in {"sr no", "sr. no.", "s.no", "serial no"}:
            continue
        link = tr.find("a", href=True)
        entries.append({
            "sr_no": cols[0],
            "case_info": cols[1],
            "party_or_advocate": cols[2] if len(cols) > 2 else "",
            "stage_or_purpose": cols[3] if len(cols) > 3 else "",
            "order_url": urljoin(ECOURTS_BASE, link["href"]) if link else "",
        })
    return entries


async def _to_data_uri_from_img_src(
    client: httpx.AsyncClient, raw_src: str
) -> tuple[str | None, str]:
    cleaned = raw_src.strip().strip('"').strip("'").replace("\\", "")
    if cleaned.startswith("data:image/"):
        return cleaned, "inline-data-uri"

    img_url = clean_ecourts_captcha_url(cleaned)
    try:
        img_resp = await client.get(
            img_url,
            headers={
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                "Connection": "close",
            },
        )
    except httpx.HTTPError as exc:
        return None, f"url={img_url} error={type(exc).__name__}: {exc}"

    ct = img_resp.headers.get("content-type", "").split(";")[0].strip().lower()
    if img_resp.status_code != 200 or not ct.startswith("image/"):
        return None, f"url={img_url} status={img_resp.status_code} ct={ct}"

    b64 = base64.b64encode(img_resp.content).decode()
    return f"data:{ct};base64,{b64}", "ok"


async def _extract_captcha_from_div_html(
    client: httpx.AsyncClient, div_html: str
) -> str | None:
    if not div_html:
        return None
    soup = BeautifulSoup(div_html, "html.parser")
    img = soup.find("img")
    if img and img.get("src"):
        uri, _ = await _to_data_uri_from_img_src(client, str(img["src"]))
        if uri:
            return uri
    img_match = re.search(
        r'((?:/?ecourtindia_v6/)?vendor/securimage/securimage_show\.php\?[^"\'\\s<>]+)',
        div_html,
        re.I,
    )
    if img_match:
        uri, _ = await _to_data_uri_from_img_src(client, img_match.group(1))
        if uri:
            return uri
    return None


async def _fetch_ecourts_captcha(
    client: httpx.AsyncClient,
    referer: str = ECOURTS_BASE,
) -> tuple[str | None, str, str | None, str]:
    """POSTs to eCourts getCaptcha first; falls back to GET if POST fails or returns errormsg."""
    captcha_url = urljoin(ECOURTS_BASE, CAPTCHA_PATH)
    ajax_headers = {
        "Origin": ECOURTS_BASE.rstrip("/"),
        "Referer": referer,
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01",
    }

    cap_resp = None
    mode = "post"
    post_err = ""
    try:
        cap_resp = await client.post(
            captcha_url,
            data={"ajax_req": "true", "app_token": ""},
            headers=ajax_headers,
        )
    except httpx.HTTPError as exc:
        post_err = f"{type(exc).__name__}: {exc}"
        cap_resp = None

    def _has_errormsg(resp: httpx.Response | None) -> bool:
        if resp is None or resp.status_code != 200:
            return True
        parsed, _ = _decode_json_payload(resp.text)
        return bool(parsed and parsed.get("errormsg"))

    if _has_errormsg(cap_resp):
        mode = "get"
        try:
            cap_resp = await client.get(captcha_url, headers=ajax_headers)
        except httpx.HTTPError as exc:
            return None, "", None, f"post_err={post_err!r} get_err={type(exc).__name__}: {exc}"

    if cap_resp is None or cap_resp.status_code != 200:
        status = cap_resp.status_code if cap_resp else "none"
        return None, "", None, f"mode={mode} post_err={post_err!r} status={status}"

    content_type = cap_resp.headers.get("content-type", "").lower()
    app_token = ""
    debug_src: str | None = None
    keys: list[str] = []

    if "image/" in content_type:
        ct = content_type.split(";")[0].strip()
        return f"data:{ct};base64," + base64.b64encode(cap_resp.content).decode(), "", None, f"mode={mode} ok"

    raw_body = cap_resp.text
    parsed_json, json_err = _decode_json_payload(raw_body)
    if parsed_json:
        keys = list(parsed_json.keys())
        app_token = str(parsed_json.get("app_token") or parsed_json.get("token") or "").strip()
        html_fragment = str(
            parsed_json.get("div_captcha")
            or parsed_json.get("captcha_html")
            or parsed_json.get("captcha")
            or parsed_json.get("html")
            or parsed_json.get("data")
            or ""
        )
    else:
        html_fragment = raw_body
        token_match = re.search(
            r'app_token["\']?\s*[:=]\s*["\']?([a-f0-9]{16,64})', raw_body, re.I
        )
        if token_match:
            app_token = token_match.group(1)

    soup = BeautifulSoup(html_fragment, "html.parser")
    img = soup.find("img")
    if img and img.get("src"):
        debug_src = str(img["src"])
        captcha_uri, diag = await _to_data_uri_from_img_src(client, debug_src)
        return captcha_uri, app_token, debug_src, f"mode={mode} {diag}"

    img_match = re.search(
        r'((?:/?ecourtindia_v6/)?vendor/securimage/securimage_show\.php\?[^"\'\\s<>]+)',
        html_fragment,
        re.I,
    )
    if img_match:
        debug_src = img_match.group(1)
        captcha_uri, diag = await _to_data_uri_from_img_src(client, debug_src)
        return captcha_uri, app_token, debug_src, f"mode={mode} regex {diag}"

    snippet = re.sub(r"\s+", " ", raw_body)[:220]
    return (
        None,
        app_token,
        debug_src,
        f"mode={mode} ct={content_type} keys={keys} json_err={json_err} body={snippet!r}",
    )


@app.get("/")
def root():
    return {"service": "NyaySetu Court API", "health": "/api/health"}


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/causelist/init")
async def init_causelist_lookup():
    async with build_client() as client:
        causelist_referer = urljoin(ECOURTS_BASE, CAUSELIST_PAGE_PATH)
        try:
            await client.get(ECOURTS_BASE)
            await client.get(causelist_referer, headers={"Referer": ECOURTS_BASE})
        except httpx.HTTPError as exc:
            return {
                "cached": False,
                "captcha": None,
                "blocked_upstream": True,
                "fallback_portal_url": ECOURTS_BASE,
                "diag": f"init error={type(exc).__name__}: {exc}",
                "app_token": "",
                "session_cookies": dict(client.cookies),
            }

        captcha_uri, app_token, debug_src, diag = await _fetch_ecourts_captcha(
            client, referer=causelist_referer
        )
        if not captcha_uri:
            return {
                "cached": False,
                "captcha": None,
                "blocked_upstream": True,
                "fallback_portal_url": ECOURTS_BASE,
                "diag": f"raw_src={debug_src!r}, {diag}",
                "app_token": app_token,
                "session_cookies": dict(client.cookies),
            }

        return {
            "cached": False,
            "captcha": captcha_uri,
            "blocked_upstream": False,
            "app_token": app_token,
            "session_cookies": dict(client.cookies),
        }


@app.get("/api/case/{cnr}/init")
async def init_case_lookup(cnr: str):
    clean_cnr = normalize_cnr(cnr)

    async with build_client() as client:
        try:
            await client.get(ECOURTS_BASE)
        except httpx.HTTPError as exc:
            return {
                "cached": False,
                "cnr": clean_cnr,
                "captcha": None,
                "blocked_upstream": True,
                "fallback_portal_url": ECOURTS_BASE,
                "diag": f"init error={type(exc).__name__}: {exc}",
                "app_token": "",
                "session_cookies": dict(client.cookies),
            }

        captcha_uri, app_token, debug_src, diag = await _fetch_ecourts_captcha(client)
        if not captcha_uri:
            return {
                "cached": False,
                "cnr": clean_cnr,
                "captcha": None,
                "blocked_upstream": True,
                "fallback_portal_url": ECOURTS_BASE,
                "diag": f"raw_src={debug_src!r}, {diag}",
                "app_token": app_token,
                "session_cookies": dict(client.cookies),
            }

        return {
            "cached": False,
            "cnr": clean_cnr,
            "captcha": captcha_uri,
            "blocked_upstream": False,
            "app_token": app_token,
            "session_cookies": dict(client.cookies),
        }


@app.post("/api/case/verify")
async def verify_case_lookup(payload: CaptchaVerifyRequest):
    clean_cnr = normalize_cnr(payload.cnr)

    form_data = {
        "cino": clean_cnr,
        "fcaptcha_code": payload.captcha_text.strip(),
        "ajax_req": "true",
        "app_token": payload.app_token,
    }

    async with build_client(payload.session_cookies) as client:
        try:
            resp = await client.post(
                urljoin(ECOURTS_BASE, CNR_SEARCH_PATH),
                data=form_data,
                headers={
                    "Origin": ECOURTS_BASE.rstrip("/"),
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Upstream connection error: {exc}")

        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Upstream error: {resp.status_code}")

        raw_text = resp.text
        parsed_json, _ = _decode_json_payload(raw_text)
        if parsed_json is not None:
            err_msg = parsed_json.get("errormsg")
            if parsed_json.get("status") is False or err_msg or "Invalid Captcha" in str(parsed_json):
                raise HTTPException(
                    status_code=400,
                    detail=str(err_msg or "Invalid CAPTCHA or session expired."),
                )
            html_text = str(parsed_json.get("cino_data") or parsed_json.get("html") or "")
        else:
            html_text = raw_text

        if "Invalid Captcha" in html_text or "Captcha Failed" in html_text:
            raise HTTPException(status_code=400, detail="Invalid CAPTCHA. Refresh and try again.")

        parsed = parse_key_value_tables(html_text)
        return {
            "cnr": clean_cnr,
            "session_cookies": dict(client.cookies),
            "parsed": parsed,
        }


@app.post("/api/causelist/fetch")
async def fetch_cause_list(payload: CauseListRequest):
    if not payload.app_token.strip():
        raise HTTPException(
            status_code=400,
            detail="app_token is required. Call /api/causelist/init and refresh CAPTCHA first.",
        )

    dmy_date = normalize_date_dmy(payload.causelist_date)
    court_no_raw = unquote(payload.court_no.strip())
    est_code = payload.est_code.strip()
    if (not est_code or not est_code.isdigit()) and "^" in court_no_raw:
        est_code = court_no_raw.split("^", 1)[0]

    form_data = {
        "CL_court_no": court_no_raw,
        "causelist_date": dmy_date,
        "cause_list_captcha_code": payload.captcha_text.strip(),
        "court_name_txt": payload.court_name_txt,
        "state_code": payload.state_code,
        "dist_code": payload.dist_code,
        "court_complex_code": payload.court_complex_code,
        "est_code": est_code,
        "cicri": payload.cicri,
        "selprevdays": payload.selprevdays,
        "ajax_req": "true",
        "app_token": payload.app_token.strip(),
    }

    delimeter_val = (payload.delimeter_value or ECOURTS_DELIMETER_VALUE).strip()
    extra_name = (payload.extra_header_name or ECOURTS_EXTRA_HEADER_NAME).strip()
    extra_val = (payload.extra_header_value or delimeter_val).strip()

    extra_headers: dict[str, str] = {
        "Origin": "https://services.ecourts.gov.in",
        "Referer": "https://services.ecourts.gov.in/",
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01",
    }
    if delimeter_val:
        extra_headers[ECOURTS_DELIMETER_NAME] = delimeter_val
    if extra_name and extra_val:
        extra_headers[extra_name] = extra_val

    async with build_client(payload.session_cookies) as client:
        try:
            resp = await client.post(
                urljoin(ECOURTS_BASE, CAUSELIST_PATH),
                data=form_data,
                headers=extra_headers,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Upstream connection error: {exc}")

        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"Upstream error: {resp.status_code}")

        raw_text = resp.text
        parsed_json, json_err = _decode_json_payload(raw_text)
        upstream_keys: list[str] = []
        upstream_error: str | None = json_err
        returned_app_token: str = ""
        next_captcha_uri: str | None = None

        if parsed_json is not None:
            upstream_keys = list(parsed_json.keys())
            returned_app_token = str(parsed_json.get("app_token") or "")
            err_val = (
                parsed_json.get("errormsg")
                or parsed_json.get("error")
                or parsed_json.get("msg")
                or parsed_json.get("error_msg")
            )
            if err_val:
                upstream_error = str(err_val)
            html_text = str(
                parsed_json.get("case_data")
                or parsed_json.get("cause_list_html")
                or parsed_json.get("casetype_list")
                or parsed_json.get("html")
                or parsed_json.get("data")
                or ""
            )
            div_captcha_html = str(parsed_json.get("div_captcha") or "")
            if div_captcha_html:
                next_captcha_uri = await _extract_captcha_from_div_html(client, div_captcha_html)
        else:
            html_text = raw_text

        if "Invalid Captcha" in html_text or "Captcha Failed" in html_text:
            raise HTTPException(status_code=400, detail="Invalid CAPTCHA for cause list.")

        entries = parse_cause_list_html(html_text)
        preview = re.sub(
            r"\s+", " ", BeautifulSoup(html_text, "html.parser").get_text(" ", strip=True)
        )[:300]
        no_record = "record not found" in preview.lower()

        if upstream_error and not entries and not no_record:
            raise HTTPException(
                status_code=400,
                detail={
                    "message": "eCourts rejected the cause list request.",
                    "upstream_error": upstream_error,
                    "app_token": returned_app_token,
                    "next_captcha": next_captcha_uri,
                    "session_cookies": dict(client.cookies),
                },
            )

        response: dict[str, Any] = {
            "court_no": payload.court_no,
            "date": dmy_date,
            "count": len(entries),
            "items": entries,
            "no_record": no_record,
            "status_message": preview if no_record else "",
            "app_token": returned_app_token,
            "next_captcha": next_captcha_uri,
            "session_cookies": dict(client.cookies),
        }
        if not entries:
            response["diag"] = {
                "upstream_status": resp.status_code,
                "upstream_keys": upstream_keys,
                "upstream_error": upstream_error,
                "text_preview": preview,
            }
        return response


@app.get("/api/causelist")
async def get_cached_cause_list(
    court_code: str = Query(..., min_length=2),
    date: str = Query(..., min_length=8),
):
    dmy_date = normalize_date_dmy(date)
    return {
        "court_code": court_code,
        "date": dmy_date,
        "cached": True,
        "items": [],
    }