"""Local retrieval with per-requirement progress for bounded chat requests."""

from collections import Counter

from .qwen_claims import search_keys


class ReportReader:
    def __init__(self, tools):
        self.tools = tools
        self.report = tools.report
        self.index = {ref: search_keys(text) for ref, text in self.report.items()}
        self.frequencies = Counter(key for keys in self.index.values() for key in keys)
        self.presented = {}
        self.checked = {}
        self.page = {}
        self.focus = []
        self.cited = {}

    def rank(self, queries):
        """Interleave local searches so a long requirement cannot eclipse the rest."""
        rankings = []
        for query in queries:
            keys = search_keys(query)

            def score(ref, keys=keys):
                return sum(
                    1 / self.frequencies[key] for key in sorted(keys & self.index[ref])
                )

            rankings.append(sorted(self.index, key=score, reverse=True))
        return list(dict.fromkeys(ref for row in zip(*rankings) for ref in row))

    def pending(self, source):
        progress = self.checked.get(source, {})
        return {r for r, t in self.report.items() if progress.get(r, -1) < len(t)}

    def coverage(self):
        unread = [
            r for r, t in self.report.items() if self.presented.get(r, -1) < len(t)
        ]
        pending = (
            set().union(*(self.pending(s) for s in self.checked))
            if self.checked and all(self.checked.values())
            else set(self.report)
        )
        return {
            "indexed": len(self.report),
            "presented": len(self.presented),
            "read": len(self.report) - len(unread),
            "checked": len(self.report) - len(pending),
            "unread": unread,
            "unchecked": sorted(pending),
        }

    def pack(self, sources, queries, required, verify, fits):
        """Render real text slices. Checking a page is separate from showing it."""
        self.page = {}
        rows = []
        order = self.rank(queries) if queries else []
        waiting = {} if verify else {s: self.pending(s) for s in sources}
        pending = set().union(*waiting.values())
        if not verify:
            order = [r for r in order if r in pending]
        candidates = dict.fromkeys(required + ([] if verify else self.focus) + order)
        for ref in candidates:
            if not verify and len(rows) >= 48:
                break
            text = self.report[ref]
            start = 0
            if verify:
                start = self.cited.get((sources[0], ref), 0)
            elif ref in pending:
                start = min(
                    self.checked.get(s, {}).get(ref, 0)
                    for s in sources
                    if ref in waiting[s]
                )
            row = {"id": ref, "text": text[start:]}
            if fields := self.tools.fields.get(ref):
                row["fields"] = fields
            rows.append(row)
            if start or not fits(rows):
                # Prefer whole rows. Only split a row that cannot be sent on
                # its own or was specifically requested by the caller.
                if len(rows) > 1 and ref not in required:
                    rows.pop()
                    break
                row.update(offset=start, length=len(text))
                low, high = start, min(len(text), start + 5000)
                while low < high:
                    mid = (low + high + 1) // 2
                    row["text"] = text[start:mid]
                    if fits(rows):
                        low = mid
                    else:
                        high = mid - 1
                if low == start:
                    rows.pop()
                    continue
                row["text"] = text[start:low]
            self.page[ref] = (start, start + len(row["text"]))
        return rows

    def shown(self):
        for ref, (start, end) in self.page.items():
            previous = self.presented.get(ref, 0)
            if start <= previous:
                self.presented[ref] = max(previous, end)
        self.tools.read.update(self.page)

    def accept(self, source, refs):
        progress = self.checked.setdefault(source, {})
        for ref, (start, end) in self.page.items():
            previous = progress.get(ref, 0)
            if start <= previous:
                progress[ref] = max(previous, end)
            if ref in refs:
                self.cited[source, ref] = start
        return bool(self.pending(source))
