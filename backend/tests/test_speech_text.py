"""
Cutting a reply into pieces to be spoken, and what is said for each.

The chunker's two guarantees — nothing lost, and the same pieces however the
provider tokenises the reply — are checked for every text here at every token
size. The rest are tables: a text, and where it should be cut.
"""

import random
import re

import pytest

from app.services.speech_text import (
    MAX_CHUNK_LEN,
    MIN_FIRST_CHUNK_LEN,
    MIN_SENTENCE_LEN,
    SpeechChunker,
    speakable,
    spoken_len,
)


def chunk(text: str, size: int = 4) -> list[str]:
    """Every piece, exactly as cut."""
    c = SpeechChunker()
    pieces = []
    for i in range(0, len(text), size):
        pieces += c.feed(text[i : i + size])
    return pieces + c.flush()


def spoken(text: str, size: int = 4) -> list[str]:
    return [p.strip() for p in chunk(text, size) if p.strip()]


# (text, the pieces it should be spoken in)
CASES = {
    "english": (
        "Sure thing, let me look that up. It is open today! Shall we go? Yes.",
        ["Sure thing,", "let me look that up.", "It is open today!", "Shall we go?", "Yes."],
    ),
    "short-openings-merge": (
        "Hi, I am well. Ok. That is good news.",
        ["Hi, I am well.", "Ok. That is good news."],
    ),
    "decimals-and-versions": (
        "It costs 3.14 dollars in v2.0.1 today. Pay at 10:30 with 1,000 coins. Fine?",
        [
            "It costs 3.14 dollars in v2.0.1 today.",
            "Pay at 10:30 with 1,000 coins.",
            "Fine?",
        ],
    ),
    "titles": (
        "You should talk to Dr. Smith at the clinic. Mr. Jones and Mrs. Lee agree. Good.",
        [
            "You should talk to Dr. Smith at the clinic.",
            "Mr. Jones and Mrs. Lee agree.",
            "Good.",
        ],
    ),
    "latin-abbreviations": (
        "Bring some fruit e.g. apples vs. pears. Or drinks, i.e. water etc. for all. Done now.",
        [
            "Bring some fruit e.g. apples vs. pears.",
            "Or drinks, i.e. water etc. for all.",
            "Done now.",
        ],
    ),
    "etc-can-end-a-sentence": (
        "Bring apples and pears etc. Then we can start.",
        ["Bring apples and pears etc.", "Then we can start."],
    ),
    "acronyms": (
        "They moved to the U.S. in 1990 at 5 p.m. sharp. They love the U.S. They stayed.",
        ["They moved to the U.S. in 1990 at 5 p.m. sharp.", "They love the U.S.", "They stayed."],
    ),
    "initials": (
        "It was by J. K. Rowling and Samuel L. Jackson. I would pick option B. It is safer.",
        [
            "It was by J. K. Rowling and Samuel L. Jackson.",
            "I would pick option B.",
            "It is safer.",
        ],
    ),
    "no-as-a-number-and-as-an-answer": (
        "Please see No. 5 on the list. Is it far? The answer is no. You can walk.",
        ["Please see No. 5 on the list.", "Is it far?", "The answer is no.", "You can walk."],
    ),
    "numbered-list": (
        "1. **Pasta** with sauce\n2. **Salad**, very fresh\n3. Soup. It is hot.\n\nEnjoy them!",
        [
            "1. **Pasta** with sauce",
            "2. **Salad**, very fresh",
            "3. Soup.",
            "It is hot.",
            "Enjoy them!",
        ],
    ),
    "numbered-list-after-a-sentence": (
        "Try these dishes. They are easy.\n1. Pasta.\n2. Salad.\n",
        ["Try these dishes.", "They are easy.", "1. Pasta.", "2. Salad."],
    ),
    "bullets-and-headings": (
        "Ingredients:\n- two eggs\n- some flour\n## Method\nMix them well.",
        ["Ingredients:", "- two eggs", "- some flour", "## Method\nMix them well."],
    ),
    "a-number-ending-a-sentence": (
        "She was born in 1990. He is only 42. They met.",
        ["She was born in 1990.", "He is only 42.", "They met."],
    ),
    "urls": (
        "Look at https://example.com/a.b?c=1,2! It is good. Or try www.example.org. Bye now.",
        [
            "Look at https://example.com/a.b?c=1,2!",
            "It is good.",
            "Or try www.example.org.",
            "Bye now.",
        ],
    ),
    "a-link-is-never-cut": (
        "First read [The guide. Part two, revised](https://example.com/g_(x)) today. Then rest.",
        [
            "First read [The guide. Part two, revised](https://example.com/g_(x)) today.",
            "Then rest.",
        ],
    ),
    "brackets-that-are-not-a-link": (
        "He wrote it [sic. twice] in a letter. We kept it.",
        ["He wrote it [sic.", "twice] in a letter.", "We kept it."],
    ),
    "code-fence": (
        "Here is the code:\n```python\n# One. Two. Three.\nprint('hi, there. you')\n```\nIt prints. Try it out!",
        [
            "Here is the code:",
            "```python\n# One. Two. Three.\nprint('hi, there. you')\n```",
            "It prints.",
            "Try it out!",
        ],
    ),
    "code-fence-first-leaves-the-opening-quick": (
        "```\nx = 1. \n```\nWell then, that is all of the code. Bye.",
        ["```\nx = 1. \n```", "Well then,", "that is all of the code.", "Bye."],
    ),
    "tilde-and-long-fences": (
        "First one.\n~~~\na. b. c.\n~~~\nSecond one.\n````md\n```\nx. y.\n```\n````\nDone here.",
        [
            "First one.",
            "~~~\na. b. c.\n~~~",
            "Second one.",
            "````md\n```\nx. y.\n```\n````",
            "Done here.",
        ],
    ),
    "unclosed-fence": (
        "Here you go now.\n```js\nlet a = 1. \nlet b",
        ["Here you go now.", "```js\nlet a = 1. \nlet b"],
    ),
    "inline-triple-backticks": (
        "Please run ```npm install``` first. Then start it.",
        ["Please run ```npm install``` first.", "Then start it."],
    ),
    "marks-mentioned-in-a-sentence": (
        "To start a code block, type ``` on its own line.\nThen write your code. Close it the same way.",
        [
            "To start a code block,",
            "type ``` on its own line.",
            "Then write your code.",
            "Close it the same way.",
        ],
    ),
    "marks-mentioned-after-a-cut": (
        "You can do it like this. ``` on its own line opens one.\nThen write your code. Close it.",
        [
            "You can do it like this.",
            "``` on its own line opens one.",
            "Then write your code.",
            "Close it.",
        ],
    ),
    "marks-mentioned-with-one-word-after": (
        "You open it with ```.\nThen write the code. Then close it.",
        ["You open it with ```.", "Then write the code.", "Then close it."],
    ),
    "marks-mentioned-in-list-items": (
        "Do it like this.\n- Put ``` before the code\n- Put ``` after the code\nThat is all of it. Goodbye now.",
        [
            "Do it like this.",
            "- Put ``` before the code",
            "- Put ``` after the code\nThat is all of it.",
            "Goodbye now.",
        ],
    ),
    "code-on-the-line-that-opens-the-fence": (
        "Run this: ```npm install express\nnpm start\n```\nThen open the page. It should say hello.",
        [
            "Run this:",
            "```npm install express\nnpm start\n```",
            "Then open the page.",
            "It should say hello.",
        ],
    ),
    "fence-with-a-title-in-a-list": (
        "Here are the steps.\n- ```js title=a b\nx. y. z\n```\nThat is all of it.",
        ["Here are the steps.", "-", "```js title=a b\nx. y. z\n```", "That is all of it."],
    ),
    "fence-closed-on-the-last-line-of-code": (
        "Run this: ```bash\nls -la```\nThis lists every file. Try it now.",
        ["Run this:", "```bash\nls -la```", "This lists every file.", "Try it now."],
    ),
    "emoji": (
        "That sounds wonderful! 🙂 Let us begin 👩‍👩‍👧. 1️⃣ is first.",
        ["That sounds wonderful!", "🙂 Let us begin 👩‍👩‍👧.", "1️⃣ is first."],
    ),
    "quotes": (
        '"Really?" she asked. "Yes," he said. “It is so.” They left.',
        ['"Really?" she asked.', '"Yes," he said.', "“It is so.” They left."],
    ),
    "chinese": (
        "当然可以，我来帮你。今天天气很好！你想去哪里？我们走吧。",
        ["当然可以，", "我来帮你。", "今天天气很好！", "你想去哪里？", "我们走吧。"],
    ),
    "chinese-quotes-and-runs": (
        '他对我说：“你好。”然后他走了！！真的吗？！她说"是的。"我笑了。「好。」『对。』完了。',
        [
            "他对我说：",
            "“你好。”",
            "然后他走了！！",
            "真的吗？！",
            '她说"是的。"',
            "我笑了。",
            "「好。」『对。』",  # each too short to stand alone
            "完了。",
        ],
    ),
    "chinese-ascii-punctuation": (
        "今天天气很好!我们出去吧.价格是3.5元,很便宜.",
        ["今天天气很好!", "我们出去吧.", "价格是3.5元,很便宜."],
    ),
    "chinese-list-and-numbers": (
        "时间是10：30，价格是1，000元。\n1、苹果很甜\n2、香蕉很软\n",
        ["时间是10：30，", "价格是1，000元。", "1、苹果很甜", "2、香蕉很软"],
    ),
    "chinese-with-a-url": (
        "请看https://example.com/a,b。这个网站很好。",
        ["请看https://example.com/a,b。", "这个网站很好。"],
    ),
    "japanese": (
        "はい、もちろんです。「今日は晴れです。」と彼は言いました。行きましょうか？ええ。",
        [
            "はい、もちろんです。",
            "「今日は晴れです。」",
            "と彼は言いました。",
            "行きましょうか？",
            "ええ。",
        ],
    ),
    "korean": (
        "안녕하세요. 오늘은 날씨가 좋네요! 어디로 갈까요? 버전 3.14를 쓰세요.",
        ["안녕하세요.", "오늘은 날씨가 좋네요!", "어디로 갈까요?", "버전 3.14를 쓰세요."],
    ),
    "hindi": (
        "नमस्ते, मैं ठीक हूँ। आज मौसम अच्छा है। डॉ. शर्मा कहाँ हैं? वे घर पर हैं॥ ठीक है।",
        [
            "नमस्ते, मैं ठीक हूँ।",
            "आज मौसम अच्छा है।",
            "डॉ. शर्मा कहाँ हैं?",
            "वे घर पर हैं॥",
            "ठीक है।",
        ],
    ),
    "arabic": (
        "أهلا وسهلا بك، كيف حالك اليوم؟ أنا بخير. قابلت د. أحمد أمس، وكان سعيدا. وداعا الآن.",
        [
            "أهلا وسهلا بك،",
            "كيف حالك اليوم؟",
            "أنا بخير.",
            "قابلت د. أحمد أمس، وكان سعيدا.",
            "وداعا الآن.",
        ],
    ),
    "urdu": (
        "یہ بہت اچھا ہے۔ آپ کیسے ہیں؟ شکریہ جناب۔",
        ["یہ بہت اچھا ہے۔", "آپ کیسے ہیں؟", "شکریہ جناب۔"],
    ),
}

# Long and awkward ones, where only the guarantees are checked.
AWKWARD = [
    "word " * 90,
    "字" * 300,
    "カタカナ、" * 60,
    "가나다 " * 80,
    "हिन्दी शब्द " * 60,
    "كلمة " * 90,
    "https://example.com/" + "a" * 400 + " and then more words follow. End.",
    "See [a very long label, with. stops](https://example.com/" + "b" * 400 + ") for more. End.",
    "[" + "never closed. " * 40,
    "请看[标签](https://example.com/" + "c" * 300 + ")这里有很多字" * 20,
    "a" * 500,
    "```" * 7 + "\n``` ``\n~~~ `x` ```y``` z. \n``` q",
    "U.S. " * 50 + "etc. " * 20,
    " \n\n \n Leading blank. \n\n\n Trailing blank. \n ",
    "...!?。。」」\n1.\n2.\n- \n#\n",
]
ALL_TEXTS = [t for t, _ in CASES.values()] + AWKWARD


@pytest.mark.parametrize("name", CASES)
def test_where_a_reply_is_cut(name):
    text, expected = CASES[name]
    assert spoken(text) == expected


@pytest.mark.parametrize("text", ALL_TEXTS, ids=range(len(ALL_TEXTS)))
def test_nothing_is_lost_and_token_size_does_not_matter(text):
    whole = chunk(text, len(text))
    for size in range(1, len(text) + 1):
        pieces = chunk(text, size)
        assert "".join(pieces) == text, size
        assert pieces == whole, size


def test_the_guarantees_hold_for_random_mixtures():
    bits = [
        "Dr. ", "U.S. ", "no. ", "etc. ", "B. ", "3.", "14 ", "\n", "\n\n", "1. ", "\n2、", "- ",
        "```", "``", "~~~", "```py\n", "[", "](", ")", "[a. b](http://x.y/z)", "https://a.b/c. ",
        "。", "」", "”", '"', "，", "你好", "はい", "안녕 ", "नमस्ते। ", "مرحبا، ", "🙂", " ", "word ",
        "Hello there. ", "字" * 40, "x" * 90, "**", "! ", "?", "؟",
    ]  # fmt: skip
    rng = random.Random(7)
    for _ in range(1500):
        text = "".join(rng.choices(bits, k=rng.randint(1, 25)))
        whole = chunk(text, len(text))
        assert "".join(whole) == text
        for size in (1, 2, 3, 7, 20):
            assert chunk(text, size) == whole, (size, text)


@pytest.mark.parametrize(
    "text",
    ["word " * 90, "字" * 300, "カタカナ、" * 60, "가나다 " * 80, "हिन्दी शब्द " * 60, "كلمة " * 90],
)
def test_a_run_on_is_cut_before_it_gets_long(text):
    pieces = spoken(text)
    assert len(pieces) > 1
    assert all(spoken_len(p) <= MAX_CHUNK_LEN for p in pieces)
    # The first is available as soon as it is full, not at the end.
    c = SpeechChunker()
    assert any(c.feed(ch) for ch in text[: MAX_CHUNK_LEN + 1])


def test_a_forced_cut_prefers_the_last_pause_and_keeps_links_whole():
    text = "这是一个很长的句子没有句号，" * 10
    c = SpeechChunker()
    c._first = False  # sentence boundaries only: the commas are for the backstop
    assert all(p.endswith("，") for p in c.feed(text))

    link = "[the guide](https://example.com/" + "b" * 300 + ")"
    pieces = chunk("word " * 30 + link + " and on it goes " * 20)
    assert [p for p in pieces if link in p], pieces


# ── first-chunk latency ──────────────────────────────────────────────────────
_OLD_CLAUSE_RE = re.compile(r"(?<=[.!?,;:—])\s+")


def _old_first_chunk_at(tokens):
    """The token at which the previous splitter let the first chunk go."""
    buf = ""
    for i, token in enumerate(tokens):
        buf += token
        for m in _OLD_CLAUSE_RE.finditer(buf):
            if len(buf[: m.end()].strip()) >= MIN_FIRST_CHUNK_LEN:
                return i
        if len(buf) >= MAX_CHUNK_LEN and buf.rfind(" ", 0, MAX_CHUNK_LEN) > 0:
            return i
    return len(tokens)


@pytest.mark.parametrize(
    "text",
    [
        "Sure thing, let me look that up for you.",
        "Great question! The answer is simple.",
        "The capital of France is Paris. It is lovely.",
        "I would go with option B. It is safer.",
        "That happened in 1990. It was cold.",
        "Here are three ideas:\n1. Run\n2. Swim\n3. Rest",
        "1. Pasta with sauce\n2. Salad",
        "Well — that depends — on a few things.",
        "It is 3.5 miles away; you can walk.",
        "Here you go now. ```py\nx\n``` Done.",
        "word " * 60,
    ],
)
@pytest.mark.parametrize("size", [1, 3, 4, 8])
def test_the_first_english_chunk_is_no_later_than_it_was(text, size):
    tokens = [text[i : i + size] for i in range(0, len(text), size)]
    c = SpeechChunker()
    at = next((i for i, t in enumerate(tokens) if c.feed(t)), len(tokens))
    # A run-on is let go at the first character past the limit, not on it.
    slack = 1 if text.startswith("word") else 0
    assert at <= _old_first_chunk_at(tokens) + slack


def test_the_length_bars_are_met_in_speech_not_characters():
    assert spoken_len("hello") == 5
    assert spoken_len("你好！") == 7
    assert MIN_SENTENCE_LEN <= spoken_len("我来。") + 2
    assert spoken("好，我们现在开始吧。") == ["好，我们现在开始吧。"], "too short to stand alone"


# ── speakable ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "text, said",
    [
        ("Plain words, as they are.", "Plain words, as they are."),
        # links and URLs
        ("Read [the guide](https://example.com/a?b=c) now.", "Read the guide now."),
        ("[Foo](https://en.wikipedia.org/wiki/Foo_(bar)).", "Foo."),
        ('See [it](https://x.io "The title") there.', "See it there."),
        ("![a cat](cat.png) Cute.", "a cat Cute."),
        ("[https://www.example.com/x](https://www.example.com/x)", "example.com"),
        ("Go to https://www.example.com/a/b?c=d#e.", "Go to example.com."),
        ("(see http://user:pw@example.com:8080/x)", "(see example.com)"),
        ("Try <https://example.com/x> or www.example.org!", "Try example.com or example.org!"),
        ("请看https://example.com/x。谢谢", "请看example.com。谢谢"),
        ("The link is [here](https://example.com/very/lo", "The link is here"),
        ("An array [1, 2] (of two).", "An array [1, 2] (of two)."),
        # emphasis
        ("**Bold** and *soft* and __strong__ and _light_.", "Bold and soft and strong and light."),
        ("***Both*** and ~~gone~~.", "Both and gone."),
        ("这是**重点**内容", "这是重点内容"),
        ("**Pasta.", "Pasta."),
        ("Really good** yes", "Really good yes"),
        ("3 * 4 * 5 is 60", "3 * 4 * 5 is 60"),
        ("2**3 is 8, and 2*3*4 is 24", "2**3 is 8, and 2*3*4 is 24"),
        ("use snake_case_names or _x", "use snake_case_names or _x"),
        # line markers
        ("## Method\nMix.", "Method\nMix."),
        ("- eggs\n* milk\n• flour", "eggs\nmilk\nflour"),
        ("> Quoted words.", "Quoted words."),
        ("2. Salad", "2. Salad"),
        ("It is -5 degrees, a C# thing - really", "It is -5 degrees, a C# thing - really"),
        # code
        ("Run `npm install` first.", "Run npm install first."),
        ("Run ```npm install``` first.", "Run npm install first."),
        ("```python\nprint(1)\n```", ""),
        ("```python\nprint(1)", ""),
        ("```", ""),
        ("~~~\nx\n~~~", ""),
        ("````md\n```\nx\n```\n````", ""),
        ("Run this: ```bash\nls -la```\nIt lists files.", "Run this: \nIt lists files."),
        ("type ``` on its own line.", "type on its own line."),
        ("Type ``` on its own line.\nThen code.", "Type on its own line.\nThen code."),
        ("Before.\n```\nx\n```\nAfter.", "Before.\n\nAfter."),
        # emoji
        ("Lovely 🙂! See you 👋🏽", "Lovely! See you"),
        ("Hi🙂there", "Hi there"),
        ("👩‍👩‍👧 🇮🇳 ❤️ ✅", ""),
        ("1️⃣ is first", "1 is first"),
        ("It costs €5 → ok, 20 °C ©", "It costs €5 → ok, 20 °C ©"),
        # The zero-width joiners these scripts are written with survive.
        ("क्\u200dष می\u200cخواهم", "क्\u200dष می\u200cخواهم"),
        ("", ""),
    ],
)
def test_what_is_said(text, said):
    assert speakable(text) == said


@pytest.mark.parametrize("size", [1, 4, 999])
@pytest.mark.parametrize(
    "text,said",
    [
        (
            "Wrap your code in fences. ``` goes on the line before\nand on the line after the code. Then save it.",
            "Wrap your code in fences. goes on the line before and on the line after the code. Then save it.",
        ),
        (
            'Run this: ```js title="a.js"\nlet a = 1\n```\nThen open the page. It says hello.',
            "Run this: Then open the page. It says hello.",
        ),
        (
            "Put ``` before the code\n" + "and go on writing. " * 40 + "Goodbye now.",
            "Put before the code " + "and go on writing. " * 40 + "Goodbye now.",
        ),
    ],
)
def test_what_is_said_of_a_whole_reply(text, said, size):
    """The pieces are judged as the reply was, not each as if it stood alone."""
    c = SpeechChunker()
    pieces = [p for i in range(0, len(text), size) for p in c.feed(text[i : i + size])] + c.flush()
    assert "".join(pieces) == text
    assert " ".join(" ".join(map(speakable, pieces)).split()) == said


@pytest.mark.parametrize("size", [1, 4, 9])
def test_no_markup_or_code_is_spoken_whatever_the_cuts(size):
    text = (
        "Sure! Here is **the plan. It has steps**, see [the docs. Part 1](https://ex.com/a?b=1).\n"
        "1. Run `make`.\n2. Open https://ex.com/deep/path?x=1.\n"
        "```sh\nrm -rf /. now\n```\nThat is all 🙂."
    )
    said = " ".join(filter(None, (speakable(p) for p in chunk(text, size))))
    assert said == (
        "Sure! Here is the plan. It has steps, see the docs. Part 1. "
        "1. Run make. 2. Open ex.com. That is all."
    )
