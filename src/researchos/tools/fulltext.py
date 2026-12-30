"""Resolve public full texts from paper identifiers, never from a user-supplied download URL."""

import json
import re
from collections.abc import Callable
from contextlib import AbstractContextManager, closing, nullcontext
from time import monotonic
from urllib.parse import quote

import httpx

from researchos.tools.papers import arxiv_parts, normalize_doi, valid_arxiv_version

MAX_PDF_BYTES = 40 * 1024 * 1024
_MAX_METADATA_BYTES = 1024 * 1024
_PDF_HOSTS = frozenset(
    {
        "arxiv.org",
        "www.arxiv.org",
        "export.arxiv.org",
        "pmc.ncbi.nlm.nih.gov",
        "www.ncbi.nlm.nih.gov",
        "europepmc.org",
        "aclanthology.org",
        "openreview.net",
        "proceedings.mlr.press",
        "openaccess.thecvf.com",
        "papers.nips.cc",
        "papers.neurips.cc",
        "proceedings.neurips.cc",
        "jmlr.org",
        "www.jmlr.org",
        "ojs.aaai.org",
        "www.biorxiv.org",
        "www.medrxiv.org",
        "journals.plos.org",
        "elifesciences.org",
        "www.nature.com",
        "link.springer.com",
        "www.frontiersin.org",
    }
)
_NO_COPY = "未找到支持自动下载的开放版本，请手动导入有权使用的 PDF。"
_TOO_LARGE = "PDF 大小超过 40 MiB，请选择较小的文件。"
_TIMEOUT = "下载超时，请稍后重试或手动导入 PDF。"


class FullTextError(ValueError):
    """Safe for display without exposing API keys, response bodies or internal paths."""


def validate_pdf(content: bytes) -> None:
    """Cheap envelope check before parsing untrusted files or saving an import."""
    if len(content) > MAX_PDF_BYTES:
        raise FullTextError(_TOO_LARGE)
    if not re.match(rb"%PDF-[12]\.\d\b", content) or not content[-1024:].rstrip().endswith(
        b"%%EOF"
    ):
        raise FullTextError("文件不是完整的 PDF，请检查文件或重新下载。")


def _trusted(url: httpx.URL) -> bool:
    return (
        url.scheme == "https" and url.host in _PDF_HOSTS and url.port is None and not url.userinfo
    )


def _fetch(
    client: httpx.Client,
    url: httpx.URL,
    deadline: float,
    *,
    metadata: bool = False,
    attempt: Callable[[], AbstractContextManager[None]] = nullcontext,
) -> bytes:
    limit = _MAX_METADATA_BYTES if metadata else MAX_PDF_BYTES
    too_large = "OpenAlex 返回的元数据过大，请手动导入 PDF。" if metadata else _TOO_LARGE
    for _ in range(4):
        if not metadata and not _trusted(url):
            raise FullTextError(_NO_COPY)
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise FullTextError(_TIMEOUT)
        # Do not merge the client's auth, cookies, headers or query parameters across origins.
        request = httpx.Request(
            "GET",
            url,
            headers={
                "Accept": "application/json" if metadata else "application/pdf",
                "Accept-Encoding": "identity",
                "User-Agent": "ResearchOS (local paper library)",
            },
            extensions={"timeout": httpx.Timeout(min(15, remaining)).as_dict()},
        )
        with (
            attempt(),
            closing(client.send(request, stream=True, auth=None, follow_redirects=False)) as res,
        ):
            if not metadata and res.has_redirect_location:
                url = url.join(res.headers["location"])
                continue
            if res.status_code == 429:
                raise FullTextError("请求过于频繁，请稍后重试。")
            if res.status_code != 200:
                if metadata and res.status_code in (401, 403):
                    raise FullTextError("OpenAlex 拒绝了请求，请检查密钥或手动导入 PDF。")
                raise FullTextError(_NO_COPY)
            if res.headers.get("content-encoding", "identity").lower() != "identity":
                raise FullTextError("来源返回了不支持的压缩数据，请手动导入 PDF。")
            if not metadata and "html" in res.headers.get("content-type", "").lower():
                raise FullTextError(_NO_COPY)
            if int(res.headers.get("content-length", "0")) > limit:
                raise FullTextError(too_large)
            body = bytearray()
            for chunk in res.iter_bytes():
                if monotonic() >= deadline:
                    raise FullTextError(_TIMEOUT)
                if len(body) + len(chunk) > limit:
                    raise FullTextError(too_large)
                body.extend(chunk)
            return bytes(body)
    raise FullTextError("下载重定向次数过多，请手动导入 PDF。")


def _arxiv(value: str | None, canonical_url: str | None = None) -> httpx.URL | None:
    identifier, version = arxiv_parts(value)
    if not identifier or len(identifier) > 80 or not identifier.isascii():
        return None
    # Source records keep an unversioned ID, but their canonical link may pin the version.
    linked_id, suffix = arxiv_parts(canonical_url)
    if linked_id == identifier and not version:
        version = suffix
    if version and not valid_arxiv_version(version):
        return None
    return httpx.URL(f"https://arxiv.org/pdf/{identifier}{(version or '').lower()}")


def _open_copy(payload: object) -> httpx.URL:
    if not isinstance(payload, dict):
        raise FullTextError(_NO_COPY)
    best = payload.get("best_oa_location")
    locations = payload.get("locations")
    candidates = [best, payload.get("primary_location")]
    if isinstance(locations, list):
        candidates.extend(locations)
    first = None
    for item in candidates:
        if not isinstance(item, dict) or item.get("is_oa", item is best) is not True:
            continue
        for field in ("pdf_url", "landing_page_url"):
            value = item.get(field)
            if not isinstance(value, str) or len(value) > 4096:
                continue
            if arxiv := _arxiv(value):
                return arxiv
            if first is None and field == "pdf_url":
                try:
                    url = httpx.URL(value)
                except (httpx.InvalidURL, ValueError):
                    continue
                if _trusted(url):
                    first = url
    if first is None:
        raise FullTextError(_NO_COPY)
    return first


def _lookup(doi: str | None, canonical_url: str | None, key: str) -> httpx.URL:
    match = re.fullmatch(r"(?:https://openalex\.org/)?(W[0-9]{1,20})/?", canonical_url or "", re.I)
    if doi and len(doi) <= 512 and ".." not in doi.split("/") and "\\" not in doi:
        work = "doi:" + quote(doi, safe="/")
    elif match:
        work = match[1].upper()
    else:
        raise FullTextError(_NO_COPY)
    params = {"select": "best_oa_location,primary_location,locations"}
    if key:
        params["api_key"] = key
    return httpx.URL(f"https://api.openalex.org/works/{work}", params=params)


def download_pdf(
    client: httpx.Client,
    *,
    arxiv_id: str | None,
    doi: str | None,
    canonical_url: str | None,
    openalex_key: str = "",
    deadline: float = float("inf"),
    attempt: Callable[[], AbstractContextManager[None]] = nullcontext,
) -> bytes:
    deadline = min(deadline, monotonic() + 45)
    try:
        doi = normalize_doi(doi) or normalize_doi(canonical_url)
        url = _arxiv(arxiv_id, canonical_url) or _arxiv(canonical_url)
        if not url and doi and doi.startswith("10.48550/arxiv."):
            url = _arxiv(doi.removeprefix("10.48550/arxiv."))
        if not url:
            lookup = _lookup(doi, canonical_url, openalex_key)
            raw = _fetch(client, lookup, deadline, metadata=True, attempt=attempt)
            url = _open_copy(json.loads(raw))
        body = _fetch(client, url, deadline, attempt=attempt)
        validate_pdf(body)
        return body
    except FullTextError:
        raise
    except httpx.TimeoutException:
        raise FullTextError(_TIMEOUT) from None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError):
        raise FullTextError("无法获取论文全文，请稍后重试或手动导入 PDF。") from None
