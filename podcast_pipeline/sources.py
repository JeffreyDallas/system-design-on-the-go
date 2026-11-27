"""Extract text from local files or public HTTPS pages."""
from __future__ import annotations

import ipaddress
import re
import socket
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from .util import secure_https_url

MAX_BYTES = 2_000_000
MAX_TEXT_CHARS = 16_000
MAX_SOURCES = 8
MAX_ARTIFACT_CHARS = 8_000


def _split_markdown(text: str) -> tuple[str, str]:
    """Keep code available as evidence, but out of the spoken-source text."""
    blocks: list[str] = []

    def replace(match: re.Match[str]) -> str:
        blocks.append(match.group(0).strip())
        return "\n[NON-SPOKEN CODE OR CLI ARTIFACT OMITTED FROM NARRATION]\n"

    narrative = re.sub(r"(?ms)^(`{3,}|~{3,})[^\n]*\n.*?^\1\s*$", replace, text)
    return narrative, "\n\n".join(blocks)[:MAX_ARTIFACT_CHARS]


def _public_addresses(hostname: str) -> list[str]:
    addresses = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    if not addresses:
        raise ValueError("Source hostname did not resolve")
    public = []
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0])
        mapped = getattr(ip, "ipv4_mapped", None)
        effective = mapped or ip
        if not effective.is_global or effective.is_multicast or getattr(ip, "scope_id", None):
            raise ValueError("Sources cannot resolve to private or reserved addresses")
        public.append(str(effective))
    return list(dict.fromkeys(public))


@contextmanager
def _stream_source(client: httpx.Client, url: str):
    target = httpx.URL(secure_https_url(url))
    hostname = target.raw_host.decode("ascii")
    error = None
    with ExitStack() as stack:
        for address in _public_addresses(hostname):
            # The numeric URL pins the connection. Retain the original HTTP and TLS identity.
            try:
                response = stack.enter_context(client.stream(
                    "GET", target.copy_with(host=address, port=443),
                    headers={"Host": target.netloc.decode("ascii")},
                    extensions={"sni_hostname": hostname},
                ))
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                error = exc
                continue
            yield response
            return
    raise ValueError(f"Could not connect to source host {hostname}") from error


def fetch_url(url: str) -> tuple[str, str, str]:
    with httpx.Client(
        timeout=25, follow_redirects=False, trust_env=False,
        limits=httpx.Limits(max_keepalive_connections=0),
        headers={"User-Agent": "SystemDesignOnTheGo/0.1 (+source reader)", "Accept-Encoding": "identity"},
    ) as client:
        for _ in range(5):
            with _stream_source(client, url) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if not location:
                        raise ValueError("Redirect has no Location header")
                    url = urljoin(url, location)
                    continue
                response.raise_for_status()
                content_type = response.headers.get("content-type", "").lower()
                if not any(t in content_type for t in ("text/html", "text/plain", "application/xhtml+xml")):
                    raise ValueError(f"Unsupported source content-type: {content_type}")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError("Source must honor the request for an uncompressed response")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise ValueError("Source exceeds 2 MB extraction cap")
                text = bytes(body).decode(response.encoding or "utf-8", errors="replace")
                if "html" not in content_type:
                    narrative, artifacts = _split_markdown(text)
                    return url, narrative[:MAX_TEXT_CHARS], artifacts
                soup = BeautifulSoup(text, "html.parser")
                title = soup.title.get_text(" ", strip=True) if soup.title else url
                artifacts = "\n\n".join(
                    tag.get_text(" ", strip=True)
                    for tag in soup.select("pre, code")
                    if tag.get_text(" ", strip=True)
                )[:MAX_ARTIFACT_CHARS]
                for tag in soup.select("script,style,nav,footer,header,aside,noscript,form"):
                    tag.decompose()
                for tag in soup.select("pre, code"):
                    tag.decompose()
                element = soup.select_one("article") or soup.select_one("main") or soup.body or soup
                cleaned = element.get_text(" ", strip=True)
                return title, cleaned[:MAX_TEXT_CHARS], artifacts
        raise ValueError("Too many source redirects")


def collect_sources(inputs: list[str]) -> list[dict]:
    if not inputs or len(inputs) > MAX_SOURCES:
        raise ValueError(f"Provide 1-{MAX_SOURCES} sources (local .md/.txt files or HTTPS URLs)")
    sources = []
    for index, entry in enumerate(inputs, start=1):
        if entry.startswith("https://"):
            title, content, artifacts = fetch_url(entry)
            sources.append({"id": f"S{index}", "title": title[:160], "url": entry,
                            "text": content, "technical_artifacts": artifacts})
        else:
            path = Path(entry).expanduser().resolve()
            if path.suffix.lower() not in (".txt", ".md"):
                raise ValueError("Local source files must be .txt or .md")
            if not path.is_file() or path.stat().st_size > MAX_BYTES:
                raise ValueError(f"Missing or oversized source: {entry}")
            narrative, artifacts = _split_markdown(path.read_text(encoding="utf-8"))
            sources.append({"id": f"S{index}", "title": path.stem, "url": "",
                            "text": narrative[:MAX_TEXT_CHARS],
                            "technical_artifacts": artifacts})
        if len(sources[-1]["text"]) < 80:
            raise ValueError(f"Too little readable content in source {entry}")
    return sources
