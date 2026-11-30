"""Select observed campaign containers without importing navigation claims."""
from html.parser import HTMLParser
from .html_tools import parse_page
from urllib.parse import urlsplit


class ContainerParser(HTMLParser):
    def __init__(self, predicate):
        super().__init__(convert_charrefs=False)
        self.predicate = predicate
        self.stack = []
        self.depth = None
        self.parts = []
        self.fragments = []

    def handle_starttag(self, tag, attrs):
        void = tag in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
        if self.depth is None and self.predicate(tag, dict(attrs)):
            self.depth = len(self.stack)
            self.parts = []
        if self.depth is not None:
            self.parts.append(self.get_starttag_text())
        if not void:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if self.depth is not None:
            self.parts.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if self.depth is not None:
            self.parts.append(f"</{tag}>")
        if tag not in self.stack:
            return
        index = len(self.stack) - 1 - self.stack[::-1].index(tag)
        del self.stack[index:]
        if self.depth is not None and len(self.stack) <= self.depth:
            self.fragments.append("".join(self.parts))
            self.depth = None

    def handle_data(self, data):
        if self.depth is not None:
            self.parts.append(data)

    def handle_entityref(self, name):
        self.handle_data(f"&{name};")

    def handle_charref(self, name):
        self.handle_data(f"&#{name};")


def campaign_body(html, bank_id, url):
    selectors = {
        "ctbc": lambda tag, attrs: bool(urlsplit(url).fragment) and attrs.get('id') == urlsplit(url).fragment,
        "esun": lambda tag, attrs: attrs.get("id") == "main-content",
        "chb": lambda tag, attrs: attrs.get("id") == "content-inside",
        "yuanta": lambda tag, attrs: "event_info" in attrs.get("class", "").split(),
        "tcbbank": lambda tag, attrs: tag == "article" and "data-content" in attrs,
        "kgi": lambda tag, attrs: tag == "main" and "c-main" in attrs.get("class", "").split(),
        "sinopac": lambda tag, attrs: attrs.get("id") == "mainArea",
        "hncb": lambda tag, attrs: "event-content" in attrs.get("class", "").split(),
    }
    if bank_id not in selectors:
        return None
    parser = ContainerParser(selectors[bank_id])
    parser.feed(html)
    if len(parser.fragments) != 1:
        return None
    page = parse_page(parser.fragments[0], url)
    full = parse_page(html, url).text
    # Preserve an exact slice of the archived normalized document, so this
    # transformation cannot introduce text absent from the original receipt.
    if page.text and page.text in full:
        return page
    return None
