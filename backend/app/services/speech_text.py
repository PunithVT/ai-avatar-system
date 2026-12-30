"""
Turning a reply's text into speech-sized pieces.

Two pure pieces, with no model, socket or settings in them:

  SpeechChunker   cuts a reply into pieces to synthesise as it streams in.
                  The pieces are exact slices, so joining them gives back
                  the reply, and where they fall does not depend on how the
                  provider happened to split the reply into tokens.
  speakable       what to actually SAY for a piece: the same words without
                  the markdown, links, code and emoji.

The original text is what the transcript and the clip carry; only the
synthesiser is given `speakable`'s version.
"""

import re
from typing import List, Optional

# ── thresholds (first-frame latency vs prosody trade-off) ────────────────────
# The opening fragment ships at the first CLAUSE boundary (comma/semicolon/
# colon/dash) once it's long enough, so audio+video start as early as
# possible. Every chunk after that uses SENTENCE boundaries — fewer TTS
# calls and smoother prosody for the bulk of the reply.
#
# In units of speech, not characters: see spoken_len.
MIN_SENTENCE_LEN = 8
MIN_FIRST_CHUNK_LEN = 10  # ship the opening clause fast (~2 words)
# Force-flush a run-on with no usable punctuation so we never stall waiting
# for a boundary that may never come.
MAX_CHUNK_LEN = 200

# A character that is a whole syllable (or more): kana, CJK ideographs, Hangul.
_WIDE = "\u3041-\u3096\u30a1-\u30fa\u30fc\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3\uf900-\ufaff\U00020000-\U0003ffff"
_WIDE_RE = re.compile(f"[{_WIDE}]")
# How many Latin letters take about as long to say. 200 characters is some
# 13 s of English but 40 s of Chinese, and "当然可以，" is a full opening
# clause where five Latin letters are not.
_WIDE_WEIGHT = 3


def spoken_len(text: str) -> int:
    """Length of `text` in Latin-letter equivalents of speaking time."""
    return len(text) + (_WIDE_WEIGHT - 1) * len(_WIDE_RE.findall(text))


# ── where a piece may end ────────────────────────────────────────────────────
# Marks that end a sentence, or a clause, wherever they stand. ASCII ones do
# so only before whitespace ("3.14", "example.com").
_WIDE_ENDS = "。！？｡।॥؟۔"
_WIDE_PAUSES = "，、；：،؛"
# Belong to the sentence they close, even when they arrive a token later.
_CLOSERS = "」』”’）】》〉〕］"

_LIST_NUMBER_MARKS = ".)、．）"


def _boundary_re(ascii_marks: str, wide_marks: str) -> "re.Pattern[str]":
    return re.compile(
        rf"(?P<ascii>[{ascii_marks}])(?=\s)"
        # Chinese and Japanese typed with ASCII punctuation and no space.
        rf"|(?<=[{_WIDE}])(?P<tight>[{ascii_marks}])(?=[{_WIDE}])"
        rf"|(?P<wide>[{wide_marks}])"
        # A paragraph break, or the line break before a list item or heading.
        rf"|(?P<line>\n)(?=[ \t]*(?:\n|[-*+•][ \t]|#{{1,6}}[ \t]|\d{{1,3}}[{_LIST_NUMBER_MARKS}]))"
    )


_SENTENCE_RE = _boundary_re(".!?", _WIDE_ENDS)
_CLAUSE_RE = _boundary_re(".!?,;:—", _WIDE_ENDS + _WIDE_PAUSES)

# Abbreviations that all but never end a sentence. Kept short on purpose: a
# missing one costs an odd pause, a wrong one holds the sentence back.
_ABBREVIATIONS = frozenset("Dr Mr Mrs Ms Prof St vs e.g i.e E.g I.e Sr Sra Dra Nr डॉ प्रो د".split())
# "option B." ends a sentence; any other lone capital ("Samuel L. Jackson",
# "J. K. Rowling") is taken for an initial.
_LETTERED = frozenset(
    "answer appendix class exhibit figure grade group hepatitis letter option part plan "
    "point section team type vitamin".split()
)
_ACRONYM_RE = re.compile(r"(?:[^\W\d_]\.)+[^\W\d_]")
_LAST_WORD_RE = re.compile(r"[^\s\"'“”‘’(\[*_]+\Z")
_LIST_NUMBER = r"[ \t>*_]*(?:[-+•][ \t]+)?[*_]*\d{1,3}\Z"
_LIST_NUMBER_RE = re.compile(rf"\n{_LIST_NUMBER}")
_OPENING_LIST_NUMBER_RE = re.compile(rf"\s*{_LIST_NUMBER}")

# ── markdown that must stay in one piece ─────────────────────────────────────
# Lengths are bounded so that a stray "[" cannot hold the reply back.
_LINK_LABEL = r"\[(?P<label>[^\[\]\n]{0,200})"
_LINK_DEST = r"(?:[^()\s]|\([^()\s]{0,200}\)){0,2000}"
_LINK_RE = re.compile(rf"!?{_LINK_LABEL}\]\((?P<dest>{_LINK_DEST})(?:[ \t]+\"[^\"\n]*\")?\)")
# The end of the text so far could still turn out to be a link.
_OPEN_LINK_RE = re.compile(
    rf"!?{_LINK_LABEL}(?:\](?:\((?P<dest>{_LINK_DEST})"
    r"(?:\([^()\s]{0,200}|[ \t]+(?:\"[^\"\n]*\"?)?)?)?)?\Z"
)
_FENCE_RE = re.compile(r"`{3,}|(?:\A|(?<=\n))[ \t]*~{3,}")

_UNDECIDED = -1


# What may follow the marks that open a block when it is a language: "c++".
_LANGUAGE_RE = re.compile(r"\{?\.?[A-Za-z][\w+#.-]*(?<!\.)\}?\Z")
_SENTENCE_END_RE = re.compile(r"[.,!?。，！？]\Z|[^()]:\Z")
# Where a block that may not be one is given up on: a blank line, a list item.
_PARAGRAPH_END_RE = re.compile(rf"\n[ \t]*(?:\n|(?:[-*•+]|{_LIST_NUMBER})[ \t])")
_DOUBTFUL_FENCE_LEN = 200


class Piece(str):
    """A piece of the reply. `mid_line`: the one before it ended in the same line."""

    mid_line = False


def _has_words(line: str) -> bool:
    """Whether there is more on `line` than indentation or a list marker."""
    return any(ch.isalpha() for ch in line)


def _is_prose(info: str) -> bool:
    """Whether what follows the marks on their line goes on with a sentence."""
    if not info:
        return False
    if not any(ch.isalnum() for ch in info):
        return True  # "open it with ```."
    if len(info.split()) == 1:
        return info[-1] in ".,!?。，！？"
    return bool(_SENTENCE_END_RE.search(info))


def _find_fence(text: str, final: bool, mid_line: bool = False) -> Optional[tuple[int, int]]:
    """
    The first code fence in `text` as (start, end), or None. `end` is
    _UNDECIDED while the fence has not closed, or while it is not yet clear
    that it is one (```x``` on a single line is inline code). `mid_line`
    says that `text` continues a line which already had words on it.

    Marks can also be what a sentence is about: "type ``` on its own line."
    Taking those for a fence silences the rest of the reply; not taking a
    fence for one reads code aloud.
    """
    pos = 0
    while m := _FENCE_RE.search(text, pos):
        if final and m.end() == len(text):
            return m.start(), len(text)
        newline = text.find("\n", m.end())
        info = text[m.end() :] if newline < 0 else text[m.end() : newline]
        if "`" in info:
            pos = m.end() + len(info)
            continue
        if newline < 0:
            if not final:
                return m.start(), _UNDECIDED
            newline = len(text)
        info = info.strip()
        if _is_prose(info):
            pos = m.end()
            continue
        mark = m.group().strip()
        # On a line of its own, or after the last line of the code. The run
        # of marks must be over before it can be measured.
        run = rf"{mark[0]}{{{len(mark)},}}"
        over = rf"(?!{mark[0]})" if final else rf"(?=[^{mark[0]}])"
        line_end = r"(?=\n|\Z)" if final else r"(?=\n)"
        closing = re.compile(rf"\n[ \t]*{run}{over}|{run}[ \t]*{line_end}").search(text, newline)

        line = text[text.rfind("\n", 0, m.start()) + 1 : m.start()]
        in_a_sentence = _has_words(line) or (mid_line and "\n" not in text[: m.start()])
        if in_a_sentence and info and not _LANGUAGE_RE.match(info):
            # "Run: ```npm install x" or "Put ``` before the code": it is a
            # fence if it closes soon.
            paragraph = _PARAGRAPH_END_RE.search(text, newline)
            limit = newline + _DOUBTFUL_FENCE_LEN
            if paragraph:
                limit = min(limit, paragraph.start())
            if closing and closing.start() < limit:
                return m.start(), closing.end()
            # The marks may stand right at the limit, and not be over yet.
            if not final and not paragraph and len(text) <= limit + _DOUBTFUL_FENCE_LEN:
                return m.start(), _UNDECIDED
            pos = m.end()
            continue
        if closing:
            return m.start(), closing.end()
        return m.start(), len(text) if final else _UNDECIDED
    return None


class SpeechChunker:
    """
    Cuts a streaming reply into pieces to be spoken one at a time.

    `feed` returns the pieces that are complete, `flush` what is left at the
    end. Nothing is dropped or altered: whitespace leads the piece after it,
    and a code fence is a piece of its own (which has nothing speakable in
    it), so "".join(pieces) is the reply.

    A decision that depends on what comes next — is "U.S." the end of the
    sentence, is "[see above. " a link — waits for the next character rather
    than guessing, so the pieces are the same for any token size.
    """

    def __init__(self) -> None:
        self._buf = ""
        self._at_start = True
        # The last piece ended part-way through a line of text.
        self._mid_line = False
        # Nothing has been given to the synthesiser yet: be quick.
        self._first = True

    def feed(self, text: str) -> List[str]:
        self._buf += text
        return self._drain(final=False)

    def flush(self) -> List[str]:
        pieces = self._drain(final=True)
        if self._buf:
            pieces.append(self._piece(self._buf))
            self._buf = ""
        return pieces

    def _piece(self, text: str) -> Piece:
        piece = Piece(text)
        piece.mid_line = self._mid_line
        return piece

    def _drain(self, final: bool) -> List[str]:
        pieces: List[str] = []
        while cut := self._next_cut(final):
            piece, self._buf = self._piece(self._buf[:cut]), self._buf[cut:]
            self._at_start = False
            last_line = piece.rpartition("\n")[2]
            self._mid_line = _has_words(last_line) or (self._mid_line and "\n" not in piece)
            if self._first and any(ch.isalnum() for ch in speakable(piece)):
                self._first = False
            pieces.append(piece)
        return pieces

    def _next_cut(self, final: bool) -> int:
        """Where the next piece ends; 0 if that cannot be said yet."""
        buf = self._buf
        fence = _find_fence(buf, final, self._mid_line)
        if fence is None:
            return self._cut_text(buf, final)
        start, end = fence
        if not buf[:start].strip():
            return 0 if end == _UNDECIDED else end
        if end == _UNDECIDED:
            # Still a fence or not; what stands before it need not wait.
            return self._cut_text(buf[:start], final=False)
        return self._cut_text(buf[:start], final=True) or start

    def _cut_text(self, text: str, final: bool) -> int:
        # Nothing ends before anything has begun.
        begin = len(text) - len(text.lstrip())
        if begin == len(text):
            return 0
        min_len = MIN_FIRST_CHUNK_LEN if self._first else MIN_SENTENCE_LEN
        limit = self._limit(text)
        links = [m.span() for m in _LINK_RE.finditer(text)]
        open_link = None if final else _OPEN_LINK_RE.search(text)
        open_from = open_link.start() if open_link else len(text)

        cut = 0
        for m in (_CLAUSE_RE if self._first else _SENTENCE_RE).finditer(text, begin):
            end = self._boundary(text, m, final)
            if end == _UNDECIDED or end > open_from:
                return 0
            if not end or any(s < end < e for s, e in links):
                continue
            if spoken_len(text[begin:end]) >= min_len:
                cut = end
                break
        if limit is None or 0 < cut <= limit:
            return cut
        if open_from < limit:
            return 0
        return self._forced_cut(text, begin, limit, links, cut)

    @staticmethod
    def _limit(text: str) -> Optional[int]:
        """How much of `text` fits in one piece; None if all of it does."""
        if len(text) * _WIDE_WEIGHT <= MAX_CHUNK_LEN:
            return None
        total = 0
        for i, ch in enumerate(text):
            total += _WIDE_WEIGHT if _WIDE_RE.match(ch) else 1
            if total > MAX_CHUNK_LEN:
                return i
        return None

    def _boundary(self, text: str, m: "re.Match[str]", final: bool) -> int:
        """
        The end of the piece that `m` would close: 0 if it closes nothing
        after all, _UNDECIDED if that depends on text still to come.
        """
        at, kind = m.start(), m.lastgroup
        if kind == "line":
            return at
        if text[at] in ".、" and (
            _LIST_NUMBER_RE.search(text, 0, at)
            or (self._at_start and _OPENING_LIST_NUMBER_RE.match(text, 0, at))
        ):
            return 0  # "2." opening a list item

        if kind == "wide":
            end = at + 1
            while end < len(text) and (
                text[end] in _WIDE_ENDS
                or text[end] in _CLOSERS
                # Straight quotes do not say which they are: it closes if
                # one is open.
                or (text[end] == '"' and text.count('"', 0, end) % 2)
            ):
                end += 1
            if end == len(text):
                return end if final else _UNDECIDED
            if text[at] in _WIDE_PAUSES and text[at - 1 : at].isdigit() and text[end].isdigit():
                return 0  # 10：30
            return end

        if text[at] == "." and kind == "ascii":
            word = _LAST_WORD_RE.search(text, 0, at)
            if word:
                return self._after_word(text, word, at, final)
        return at + 1

    @staticmethod
    def _after_word(text: str, m: "re.Match[str]", at: int, final: bool) -> int:
        """Whether the "." at `at`, after the word `m`, ends a sentence."""
        word = m.group()
        if word in _ABBREVIATIONS:
            return 0
        if len(word) == 1 and word.isupper() and word != "I":
            before = text[: m.start()].split()
            return at + 1 if before and before[-1].lower() in _LETTERED else 0

        acronym = _ACRONYM_RE.fullmatch(word)
        if not acronym and word not in ("No", "no", "etc"):
            return at + 1
        # These end a sentence as often as not. What follows tells.
        following = text[at + 1 :].lstrip()
        if not following:
            return at + 1 if final else _UNDECIDED
        goes_on = following[0].isdigit() if word != "etc" else False
        if acronym or word == "etc":
            goes_on = goes_on or following[0].islower()
        return 0 if goes_on else at + 1

    @staticmethod
    def _forced_cut(text: str, begin: int, limit: int, links: list, natural: int) -> int:
        """
        A cut for a run-on: `text` is longer than one piece may be and has
        no boundary early enough (`natural` is the first, or 0).
        """

        def allowed(i: int) -> bool:
            return i > begin and not any(s < i < e for s, e in links)

        best = 0
        for i in range(limit, begin, -1):
            # Before a space, or after a pause mark.
            if (text[i].isspace() or text[i - 1] in _WIDE_PAUSES) and allowed(i):
                best = i
                break
        if best * 2 >= limit:
            return best
        # Chinese and Japanese have no spaces to wait for; cut between two
        # characters rather than leave a stub, or never cut at all.
        for i in range(limit, best, -1):
            if _WIDE_RE.match(text[i - 1]) and _WIDE_RE.match(text[i]) and allowed(i):
                return i
        if best:
            return best
        # One unbroken run (a very long URL): the first chance after it.
        for i in range(limit + 1, len(text)):
            if i == natural or (text[i].isspace() and allowed(i)):
                return i
        return 0


# ── what is said ─────────────────────────────────────────────────────────────
_URL_RE = re.compile(r"<?(?<![A-Za-z0-9])(?:https?://|www\.)(?P<rest>[!-;=?-~]+)>?", re.IGNORECASE)
_HOST_RE = re.compile(r"(?:[^\s/@?#]*@)?(?:www\.)?(?P<host>[^/\s:?#]+)", re.IGNORECASE)
_URL_TAIL_RE = re.compile(r"[.,;:!?)\]}'\"*_`]+\Z")
_LINE_MARKER_RE = re.compile(r"^[ \t]*(?:>[ \t]?)*(?:#{1,6}[ \t]+|[-*+•][ \t]+)?", re.MULTILINE)
# Paired, hugging their text, and not between letters or digits — so that
# "3 * 4", "2**3" and snake_case are left as they are.
_EMPHASIS_RES = [
    re.compile(rf"(?<![A-Za-z0-9*]){m}(?=[^\s*])(.+?)(?<=[^\s*]){m}(?![A-Za-z0-9*])", re.DOTALL)
    for m in (r"\*\*\*", r"\*\*", r"\*")
] + [
    re.compile(rf"(?<![A-Za-z0-9_]){m}(?=[^\s_])(.+?)(?<=[^\s_]){m}(?![A-Za-z0-9_])", re.DOTALL)
    for m in ("___", "__", "_")
]
_STRIKE_RE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~", re.DOTALL)
# Half of a pair whose other half is in another piece.
_HALF_BOLD_RE = re.compile(r"(?<![A-Za-z0-9*])\*{2,3}(?=[^\s*])|(?<=[^\s*])\*{2,3}(?![A-Za-z0-9*])")
_EMOJI_RE = re.compile(
    "(?:[\U0001f000-\U0001faff\u2600-\u27bf\u2b05-\u2b07\u2b1b\u2b1c\u2b50\u2b55\u231a\u231b\u23e9-\u23fa]"
    # Skin tones are in the range above; these only ever modify an emoji.
    # The joiner alone is NOT dropped: Hindi and Persian spell with it.
    "[\ufe0f\u20e3\U000e0020-\U000e007f]*\u200d?)+|\ufe0f?\u20e3|\ufe0f"
)


def _spoken_url(m: "re.Match[str]") -> str:
    tail = _URL_TAIL_RE.search(m["rest"])
    host = _HOST_RE.match(m["rest"][: tail.start()] if tail else m["rest"])
    return (host["host"] if host else "") + (tail.group() if tail else "")


def speakable(text: str) -> str:
    """
    `text` as it should be said aloud. May be empty: a code block has
    nothing in it to say.

    Only what is unmistakably markup goes. A lone * or _ may be arithmetic
    or a name, and is left alone.
    """
    # Judged as the chunker judged it, which saw what came before.
    mid_line = isinstance(text, Piece) and text.mid_line
    while fence := _find_fence(text, True, mid_line):
        text = f"{text[: fence[0]]} {text[fence[1] :]}"
    text = _LINK_RE.sub(lambda m: m["label"] or m["dest"], text)
    # The reply ended, or was cut off, part-way through a link's address.
    text = re.sub(r"!?\[([^\[\]\n]+)\]\([^()\s]*\Z", r"\1", text)
    text = _URL_RE.sub(_spoken_url, text)
    text = text.replace("`", "")
    text = _LINE_MARKER_RE.sub("", text)
    for pattern in _EMPHASIS_RES:
        text = pattern.sub(r"\1", text)
    text = _STRIKE_RE.sub(r"\1", text)
    text = _HALF_BOLD_RE.sub("", text)
    text = _EMOJI_RE.sub(" ", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" (?=[.!?,;:](?:\s|\Z))", "", text)
    return text.strip()
