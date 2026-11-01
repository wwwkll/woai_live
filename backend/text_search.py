"""MCP 正文搜索的公共行匹配工具。

直播和短剧两套 MCP 共用：关键词按行匹配，支持多关键词全部/任一命中、正则、
大小写和上下文行。返回的行号与行级编辑使用的行号一致，便于先搜索再精确修改。
"""
import re


class TextMatcher:
    def __init__(self, keywords, mode='all', regex=False, case_sensitive=False):
        if isinstance(keywords, str):
            keywords = [keywords]
        if not isinstance(keywords, list):
            raise ValueError('keywords 必须是字符串或字符串数组')
        cleaned = []
        for value in keywords:
            if not isinstance(value, str):
                raise ValueError('keywords 只能包含字符串')
            value = value.strip()
            if value:
                cleaned.append(value)
        if not cleaned:
            raise ValueError('至少提供一个搜索关键词')
        if len(cleaned) > 20:
            raise ValueError('单次最多提供 20 个关键词')
        if mode not in ('all', 'any'):
            raise ValueError('mode 只能是 all 或 any')
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            self.patterns = [(value, re.compile(value if regex else re.escape(value), flags))
                             for value in cleaned]
        except re.error as exc:
            raise ValueError('正则表达式无效：' + str(exc)) from None
        self.keywords = cleaned
        self.mode = mode

    def matches(self, text):
        found = [value for value, pattern in self.patterns if pattern.search(text or '')]
        if self.mode == 'all':
            return found if len(found) == len(self.patterns) else []
        return found

    def lines(self, text, start=1):
        """逐行匹配；行号与 split('\\n') 的行级编辑一致。"""
        hits = []
        for number, line in enumerate(str(text or '').split('\n'), start):
            found = self.matches(line)
            if found:
                hits.append({'line_no': number, 'line': line, 'matches': found})
        return hits

    def field(self, name, value):
        found = self.matches(value)
        if not found:
            return []
        return [{'line_no': 0, 'field': name, 'line': str(value), 'matches': found}]


def with_context(text, hits, context_lines=0):
    """给命中行附加前后文；上下文按同一文本的实际行号截取。"""
    if not context_lines or not hits:
        return hits
    lines = str(text or '').split('\n')
    size = max(0, min(3, int(context_lines)))
    for item in hits:
        number = int(item.get('line_no') or 0)
        if number <= 0:
            continue
        index = number - 1
        item['before'] = lines[max(0, index - size):index]
        item['after'] = lines[index + 1:index + 1 + size]
    return hits
