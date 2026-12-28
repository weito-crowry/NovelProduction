"""AAArchive-compatible HTML helpers that preserve source whitespace."""

from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag
from bs4.element import Comment, NavigableString, PageElement


def parse_document(text: str) -> BeautifulSoup:
    return BeautifulSoup(text, "html.parser")


def text_content(node: PageElement) -> str:
    """Decode entities and translate only ``br`` elements into line breaks."""
    parts: list[str] = []

    def append(current: PageElement) -> None:
        if isinstance(current, Comment):
            return
        if isinstance(current, NavigableString):
            parts.append(str(current))
        elif isinstance(current, Tag):
            if current.name in {"script", "style", "noscript"}:
                return
            if current.name == "br":
                parts.append("\n")
                return
            for child in current.children:
                append(child)

    append(node)
    return "".join(parts)


def resolved_http_url(base_url: str | None, href: str) -> str | None:
    try:
        if not href.strip():
            return None
        return normalize_http_url(urljoin(base_url or "", href))
    except TypeError, ValueError:
        return None


def document_title(
    soup: BeautifulSoup, *, prefer_open_graph: bool = False
) -> str | None:
    if prefer_open_graph:
        meta = soup.find("meta", attrs={"property": "og:title"})
        content = meta.get("content") if isinstance(meta, Tag) else None
        if isinstance(content, str):
            title = content.strip()
            if title:
                return title
    title_tag = soup.find("title")
    if isinstance(title_tag, Tag):
        title = title_tag.get_text(" ", strip=True)
        if title:
            return title
    for tag_name in ("h1", "h2", "h3"):
        tag = soup.find(tag_name)
        if isinstance(tag, Tag):
            title = tag.get_text(" ", strip=True)
            if title:
                return title
    return None


def normalize_http_url(value: str) -> str:
    """Validate HTTP(S) URL and remove only its fragment."""
    candidate = value.strip()
    try:
        parts = urlsplit(candidate)
        _ = parts.port
    except ValueError as error:
        raise ValueError("URL is malformed") from error
    if any(character.isspace() for character in parts.netloc):
        raise ValueError("URL authority must not contain whitespace")
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise ValueError("URL must use http or https and include a host")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URL user information is not supported")
    return urlunsplit(parts._replace(fragment=""))
