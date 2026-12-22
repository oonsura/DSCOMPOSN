"""HTML sanitization utility for admin announcements (Word-like rich text)."""
from html import escape
from html.parser import HTMLParser
import re

ALLOWED_TAGS = {
    'p', 'br', 'div', 'span', 'strong', 'b', 'em', 'i', 'u', 's', 'strike', 'del',
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'ul', 'ol', 'li',
    'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td',
    'blockquote', 'hr', 'a', 'img', 'sub', 'sup',
}
VOID_TAGS = {'br', 'hr', 'img'}
STRIP_CONTENT_TAGS = {'script', 'style', 'iframe', 'object', 'embed', 'svg', 'math', 'noscript', 'template'}

ALLOWED_ATTRS = {
    'a': {'href', 'target', 'rel', 'title'},
    'img': {'src', 'alt', 'title', 'width', 'height'},
    'td': {'colspan', 'rowspan', 'align', 'valign'},
    'th': {'colspan', 'rowspan', 'align', 'valign'},
}
GLOBAL_ATTRS = {'style', 'class'}

ALLOWED_STYLE_PROPS = {
    'color', 'background-color', 'background', 'text-align', 'font-size', 'font-weight',
    'font-style', 'font-family', 'text-decoration', 'line-height',
    'width', 'max-width', 'min-width', 'height', 'max-height',
    'border', 'border-color', 'border-width', 'border-style', 'border-collapse',
    'padding', 'padding-left', 'padding-right', 'padding-top', 'padding-bottom',
    'margin', 'margin-left', 'margin-right', 'margin-top', 'margin-bottom',
    'display', 'vertical-align', 'list-style-type',
}
DANGEROUS_CSS_RE = re.compile(r'(url\s*\(|expression\s*\(|javascript:|vbscript:|behavior:|@import|-moz-binding)', re.I)
SAFE_CLASS_RE = re.compile(r'^[a-zA-Z0-9_\-\s]{1,120}$')


def _sanitize_style(raw_style):
    if not raw_style or DANGEROUS_CSS_RE.search(raw_style):
        return ''
    parts = []
    for item in raw_style.split(';'):
        if ':' not in item:
            continue
        prop, val = item.split(':', 1)
        prop = prop.strip().lower()
        val = val.strip()
        if prop in ALLOWED_STYLE_PROPS and val and not DANGEROUS_CSS_RE.search(val):
            # Reject quotes/angle brackets inside style values
            if '<' in val or '>' in val:
                continue
            parts.append(f'{prop}: {val}')
    return '; '.join(parts)


def _is_safe_url(url, for_img=False):
    val = (url or '').strip()
    if not val:
        return False
    low = val.lower()
    if low.startswith(('javascript:', 'vbscript:', 'data:text', 'data:application')):
        return False
    if for_img:
        return low.startswith('/media/announcements/') or low.startswith('https://') or low.startswith('http://')
    return low.startswith(('http://', 'https://', 'mailto:', '/', '#'))


class _AnnouncementHTMLSanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.out = []
        self.skip_depth = 0
        self.open_stack = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in STRIP_CONTENT_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth or tag not in ALLOWED_TAGS:
            return
        allowed_for_tag = ALLOWED_ATTRS.get(tag, set()) | GLOBAL_ATTRS
        clean_attrs = []
        has_href = False
        has_safe_src = True if tag != 'img' else False
        for k, v in attrs:
            k_low = (k or '').lower().strip()
            if k_low.startswith('on') or k_low not in allowed_for_tag:
                continue
            v_str = v or ''
            if k_low == 'style':
                s = _sanitize_style(v_str)
                if s:
                    clean_attrs.append(('style', s))
            elif k_low == 'class':
                if SAFE_CLASS_RE.match(v_str):
                    clean_attrs.append(('class', v_str.strip()))
            elif k_low == 'href':
                if _is_safe_url(v_str, for_img=False):
                    has_href = True
                    clean_attrs.append(('href', v_str.strip()))
            elif k_low == 'src':
                if _is_safe_url(v_str, for_img=True):
                    has_safe_src = True
                    clean_attrs.append(('src', v_str.strip()))
            elif k_low == 'target':
                if v_str in ('_blank', '_self'):
                    clean_attrs.append(('target', v_str))
            elif k_low == 'rel':
                clean_attrs.append(('rel', 'noopener noreferrer'))
            elif k_low in ('colspan', 'rowspan', 'width', 'height'):
                if re.match(r'^\d{1,4}(%|px)?$', v_str.strip()):
                    clean_attrs.append((k_low, v_str.strip()))
            else:
                clean_attrs.append((k_low, v_str))

        if tag == 'img' and not has_safe_src:
            return
        if tag == 'a' and has_href:
            attr_keys = {ak for ak, _ in clean_attrs}
            if 'target' in attr_keys and 'rel' not in attr_keys:
                clean_attrs.append(('rel', 'noopener noreferrer'))

        attr_str = ''.join(f' {ak}="{escape(av, quote=True)}"' for ak, av in clean_attrs)
        self.out.append(f'<{tag}{attr_str}>')
        if tag not in VOID_TAGS:
            self.open_stack.append(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in STRIP_CONTENT_TAGS:
            if self.skip_depth > 0:
                self.skip_depth -= 1
            return
        if self.skip_depth or tag not in ALLOWED_TAGS or tag in VOID_TAGS:
            return
        if tag in self.open_stack:
            while self.open_stack:
                popped = self.open_stack.pop()
                self.out.append(f'</{popped}>')
                if popped == tag:
                    break

    def handle_startendtag(self, tag, attrs):
        tag_low = tag.lower()
        if tag_low in VOID_TAGS:
            self.handle_starttag(tag, attrs)
        else:
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)

    def handle_data(self, data):
        if not self.skip_depth:
            self.out.append(escape(data, quote=False))

    def handle_entityref(self, name):
        if not self.skip_depth and re.match(r'^[a-zA-Z0-9]+$', name):
            self.out.append(f'&{name};')

    def handle_charref(self, name):
        if not self.skip_depth and re.match(r'^[xX0-9a-fA-F]+$', name):
            self.out.append(f'&#{name};')

    def finish(self):
        while self.open_stack:
            popped = self.open_stack.pop()
            self.out.append(f'</{popped}>')
        return ''.join(self.out).strip()


def sanitize_announcement_html(raw_html):
    """ล้าง HTML ให้เหลือเฉพาะแท็กและแอตทริบิวต์ที่ปลอดภัย (กัน XSS)"""
    if not raw_html:
        return ''
    parser = _AnnouncementHTMLSanitizer()
    parser.feed(str(raw_html))
    parser.close()
    return parser.finish()
