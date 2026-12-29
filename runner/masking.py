"""Bounded literal redaction for the trusted worker's decoded log stream."""


def printable(text):
    return "".join(c if c in "\n\t" or c.isprintable() else " " for c in text)


class Masker:
    """Replace the union of matching spans, even across arbitrary read boundaries.

    Tokens have already passed input validation. The log normalization applied
    to tokens and output must agree. Tabs cannot occur in a token, so separating
    the replacement from its neighbors prevents synthesizing another token.
    """

    def __init__(self, values):
        self.tokens = {printable(value) for value in values}
        if not self.tokens or "" in self.tokens:
            raise ValueError("Missing mask value")
        self.tail = max(map(len, self.tokens)) - 1
        self.pending = ""
        self.covered = 0
        self.marker = "\t[masked]\t"
        if any(value in self.marker for value in self.tokens):
            self.marker = "\t"

    def feed(self, text, *, final=False):
        data = self.pending + printable(text)
        # Keep at most longest-token minus one characters. Every match
        # beginning before this boundary can now be decided definitively.
        stop = len(data) if final else max(0, len(data) - self.tail)
        spans = [0] * stop
        for token in self.tokens:
            start = 0
            while start < stop:
                i = data.find(token, start)
                if i < 0 or i >= stop:
                    break
                spans[i] = max(spans[i], i + len(token))
                start = i + 1  # include overlapping and nested matches
        cursor = self.covered
        chunks = []
        for i, end in enumerate(spans):
            if end:
                if i >= cursor:
                    chunks.extend((data[cursor:i], self.marker))
                cursor = max(cursor, end)
        chunks.append(data[cursor:stop])
        self.pending = data[stop:]
        self.covered = max(0, cursor - stop)
        return "".join(chunks)
