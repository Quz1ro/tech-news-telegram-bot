"""Collect public IT news and send it to one Telegram chat."""
import argparse
import html
import json
import os
import re
import sys
import textwrap
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class Source:
    name: str
    topic: str
    channel: str


SOURCES = (
    Source("ШІ ДВІЖ", "ШІ", "ai_dvizh"),
    Source("DOU #tech", "Розробка", "dou_tech"),
    Source("Межа", "Ґаджети й софт", "mezhamedia"),
    Source("AIN", "Стартапи й бізнес", "ain_ukraine"),
    Source("Держспецзв’язку", "Кібербезпека", "dsszzi_official"),
    Source("Neurobatya", "ШІ", "nneurobatyaa"),
)
RSS = (
    ("DOU RSS", "Розробка", "https://dou.ua/feed/"),
    ("OpenAI", "ШІ", "https://openai.com/news/rss.xml"),
)
PROMO = re.compile(
    r"^\W*(?:#(?:реклама|промо)|партнерськ[а-яіїє]+ матеріал|на правах реклами)"
    r"|\b(?:промокод|рекламна інтеграція|підписуйтесь на спонсора|розіграш|"
    r"промо[- ]?код|реферальн[а-яіїє]+|роздач[а-яіїє]+|раздач[а-я]+)\b",
    re.I,
)
NEURO_NOISE = re.compile(
    r"\b(?:слух[аи]|слухам|инсайд|утечка|пишут|спойлер|акци[яию]|"
    r"токенов бесплатн[а-я]+|ждем|окно в приватк[ауе]|как принимать оплату)\b",
    re.I,
)
SECURITY = re.compile(r"\b(?:CERT-UA|UAC-\d+|фішинг\w*|шкідлив\w*|вразлив\w*)\b", re.I)
BUSINESS = re.compile(
    r"стартап|інвест|фінтех|венчур|поглинан|поглинул|придбал|"
    r"онлайн|технолог|сервіс|застосун|дефенс|\b(?:IT|ІТ|AI|ШІ)\b",
    re.I,
)
AI_HEADLINE = re.compile(
    r"\b(?:ШІ|ИИ|AI|LLM|OpenAI|ChatGPT|GPT|Claude|Gemini|DeepSeek|Copilot|"
    r"нейромереж\w*|нейросет\w*|штучн\w*\s+інтелект\w*|"
    r"искусственн\w*\s+интеллект\w*|artificial intelligence|"
    r"машинн\w*\s+навчан\w*|machine learning)\b",
    re.I,
)
BULLET = re.compile(r"^\s*[🔘🔹▪•▫]\s*")


@dataclass(frozen=True)
class News:
    title: str
    source: str
    topic: str
    date: datetime
    post: str
    article: str = ""


class TelegramPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.posts = []
        self.post = None
        self.depth = 0
        self.text_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        if tag == "div" and attrs.get("data-post") and "tgme_widget_message" in classes:
            self.post = {"id": attrs["data-post"], "date": "", "lines": [("", [])]}
            self.depth = 1
            self.text_depth = 0
            return
        if self.post is None:
            return
        if tag == "div":
            self.depth += 1
            if "tgme_widget_message_text" in classes:
                self.text_depth = self.depth
        if tag == "time" and self.text_depth == 0:
            self.post["date"] = attrs.get("datetime", "")
        if self.text_depth and tag == "br":
            self.post["lines"].append(("", []))
        if self.text_depth and tag == "a" and attrs.get("href"):
            self.post["lines"][-1][1].append(attrs["href"])

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag != "div" or self.post is None:
            return
        if self.depth == self.text_depth:
            self.text_depth = 0
        self.depth -= 1
        if self.depth == 0:
            self.posts.append(self.post)
            self.post = None

    def handle_data(self, data):
        if self.text_depth:
            line, links = self.post["lines"][-1]
            self.post["lines"][-1] = (line + data, links)


def article_url(url):
    try:
        parts = urlsplit(html.unescape(url))
        host = (parts.hostname or "").removeprefix("www.")
        if (
            parts.scheme not in {"http", "https"}
            or not host
            or parts.username
            or host in {"t.me", "telegram.me", "bit.ly", "linktr.ee"}
            or parts.path.rstrip("/") in {"", "/feed", "/rss"}
        ):
            return ""
        tracking = {"fbclid", "gclid", "ref", "source", "_ga"}
        query = urlencode(sorted(
            (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if not key.casefold().startswith("utm_") and key.casefold() not in tracking
        ))
        path = parts.path.rstrip("/")
        if host == "openai.com":
            path = re.sub(r"^/[a-z]{2}-[a-z]{2}(?=/index/)", "", path, flags=re.I)
        return urlunsplit(("https", host, path, query, ""))
    except ValueError:
        return ""


def is_news(source, text, article):
    if PROMO.search(text):
        return False
    if source.channel == "dsszzi_official":
        return bool(SECURITY.search(text))
    if source.channel == "ain_ukraine":
        return bool(BUSINESS.search(text))
    if source.channel == "mezhamedia" and article.startswith("https://mezha.ua/articles/"):
        return False
    if source.channel == "nneurobatyaa":
        return not NEURO_NOISE.search(text)
    return True


def telegram_news(document, source):
    page = TelegramPage()
    page.feed(document)
    page.close()
    if not page.posts:
        raise ValueError("сторінка Telegram не містить публічних постів")
    for post in page.posts:
        if not re.fullmatch(r"[A-Za-z0-9_]+/\d+", post["id"]) or not post["date"]:
            continue
        date = datetime.fromisoformat(post["date"])
        post_url = "https://t.me/" + post["id"]
        lines = [(line.strip(), links) for line, links in post["lines"] if line.strip()]
        if not lines:
            continue
        if source.channel == "ai_dvizh" and "НОВИНИ ЗА" in lines[0][0].upper():
            # Each linked bullet in the roundup describes a separate event.
            headlines = [(BULLET.sub("", line), links) for line, links in lines if BULLET.match(line)]
        else:
            title = lines[0][0]
            if len(title) < 30 and len(lines) > 1:
                title += " " + lines[1][0]
            headlines = [(title, [link for _, links in lines for link in links])]
        for title, links in headlines:
            title = " ".join(title.split())
            article = next((url for link in links if (url := article_url(link))), "")
            if len(title) < 18 or not is_news(source, title, article):
                continue
            yield News(title, source.name, source.topic, date, post_url, article)


def rss_news(document, name, topic):
    root = ET.fromstring(document)
    if root.tag != "rss" or root.find("channel") is None:
        raise ValueError("очікувалася стрічка RSS")
    for item in root.findall("./channel/item"):
        title = " ".join(html.unescape(item.findtext("title", "")).split())
        link = article_url(item.findtext("link", ""))
        raw_date = item.findtext("pubDate", "")
        if not title or not link or not raw_date or PROMO.search(title):
            continue
        try:
            date = parsedate_to_datetime(raw_date)
        except ValueError:
            continue
        if date.tzinfo is None:
            date = date.replace(tzinfo=UTC)
        yield News(title, name, topic, date, link, link)


def fetch(url):
    request = Request(url, headers={"User-Agent": "TechNewsTelegramBot/0.1"})
    with urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8")


def fingerprint(news):
    title = unicodedata.normalize("NFKC", news.title).casefold()
    title = " ".join(re.findall(r"[^\W_]+(?:\.\d+)*", title))
    return {"title": title, "article": news.article, "date": news.date.isoformat()}


def is_duplicate(candidate, history):
    title = candidate["title"]
    words = set(title.split())
    versions = set(re.findall(r"\b\d+(?:\.\d+)*\b", title))
    for item in history:
        if candidate["article"] and candidate["article"] == item["article"]:
            return True
        other = item["title"]
        if title == other:
            return True
        other_versions = set(re.findall(r"\b\d+(?:\.\d+)*\b", other))
        if versions and other_versions and versions != other_versions:
            continue
        other_words = set(other.split())
        if len(words & other_words) >= 5 and len(words & other_words) / len(words | other_words) >= 0.72:
            return True
        if min(len(title), len(other)) >= 32 and SequenceMatcher(None, title, other).ratio() >= 0.87:
            return True
    return False


def pick_news(candidates, history, limit):
    seen = history.copy()
    ranked = []
    source_counts = Counter()
    for news in sorted(candidates, key=lambda item: item.date, reverse=True):
        entry = fingerprint(news)
        if is_duplicate(entry, seen):
            continue
        ranked.append((source_counts[news.source], news))
        source_counts[news.source] += 1
        seen.append(entry)
    # Give each source a slot before allocating a second one.
    ranked.sort(key=lambda pair: pair[0])
    return sorted((news for _, news in ranked[:limit]), key=lambda news: news.date)


def save_history(path, history):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(history, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def news_tag(news):
    if news.topic == "ШІ" or AI_HEADLINE.search(news.title):
        return "#ШІ_новини"
    return "#Загальні_новини"


def message_text(news):
    title = html.escape(textwrap.shorten(news.title, width=280, placeholder="…"))
    link = html.escape(news.article or news.post, quote=True)
    source = html.escape(news.source)
    original = f'<a href="{link}">Читати</a>'
    if news.article and news.article != news.post:
        original += f' · <a href="{html.escape(news.post, quote=True)}">{source}</a>'
    else:
        original += f" · {source}"
    return f"<b>{html.escape(news.topic)}</b>\n\n{title}\n\n{original}\n{news_tag(news)}"


class TelegramRateLimit(RuntimeError):
    def __init__(self, retry_after):
        super().__init__(f"Telegram обмежив надсилання. Пауза {retry_after} с")
        self.retry_after = retry_after


def send_message(token, chat, news):
    body = json.dumps({
        "chat_id": chat,
        "text": message_text(news),
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }).encode()
    request = Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=20) as response:
            result = json.load(response)
    except HTTPError as error:
        # Log only known reasons. The request URL contains the bot token.
        try:
            payload = json.load(error)
        except (OSError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        if error.code == 429:
            parameters = payload.get("parameters")
            retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
            if not isinstance(retry_after, int) or retry_after <= 0:
                retry_after = 60
            raise TelegramRateLimit(retry_after) from None
        description = str(payload.get("description", "")).casefold()
        reasons = {
            "chat not found": "чат не знайдено. Перевірте TELEGRAM_CHAT_ID і натисніть Start у чаті з ботом",
            "bot was blocked by the user": "бот заблокований одержувачем",
            "bot can't initiate conversation with a user": "відкрийте чат із ботом і натисніть Start",
            "not enough rights": "у бота бракує прав на надсилання повідомлень",
            "can't parse entities": "Telegram не прийняв форматування повідомлення",
            "message is too long": "повідомлення перевищує ліміт Telegram",
            "unauthorized": "Telegram не прийняв токен бота",
        }
        reason = next((message for key, message in reasons.items() if key in description), "")
        details = f". Причина: {reason}" if reason else ""
        raise RuntimeError(f"Telegram відхилив повідомлення (HTTP {error.code}){details}") from None
    except (URLError, TimeoutError, ValueError):
        raise RuntimeError("Не вдалося підтвердити відправлення до Telegram") from None
    if result.get("ok") is not True:
        raise RuntimeError("Telegram не підтвердив відправлення")


def fetch_telegram(source):
    try:
        return list(telegram_news(fetch(f"https://t.me/s/{source.channel}"), source))
    except (OSError, ValueError) as error:
        print(f"{source.name}: {error}", file=sys.stderr)
        return None


def collect(cutoff, history, limit, check_rss=True):
    candidates = []
    successes = 0
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        for source, items in zip(SOURCES, pool.map(fetch_telegram, SOURCES)):
            if items is None:
                continue
            successes += 1
            candidates.extend(item for item in items if item.date >= cutoff)
            print(f"{source.name}: {len(items)} матеріалів у стрічці")
    selected = pick_news(candidates, history, limit)
    if check_rss and len(selected) < 3:
        fallback = []
        for name, topic, url in RSS:
            try:
                items = list(rss_news(fetch(url), name, topic))
            except (OSError, ValueError, ET.ParseError) as error:
                print(f"{name}: {error}", file=sys.stderr)
                continue
            successes += 1
            fallback.extend(item for item in items if item.date >= cutoff)
            print(f"{name}: {len(items)} матеріалів у резервній стрічці")
        known = history + [fingerprint(news) for news in selected]
        if len(selected) < limit:
            selected.extend(pick_news(fallback, known, limit - len(selected)))
    if successes == 0:
        raise RuntimeError("Не вдалося прочитати жодне джерело")
    return selected


def run_batch(state, token, chat, dry_run, check_rss=True):
    now = datetime.now(UTC)
    existing = state.exists()
    history = json.loads(state.read_text(encoding="utf-8")) if existing else []
    history = [item for item in history if datetime.fromisoformat(item["date"]) >= now - timedelta(days=7)]
    cutoff = now - timedelta(hours=72 if existing else 24)
    news = collect(cutoff, history, limit=12, check_rss=check_rss)
    print(f"Нових матеріалів: {len(news)}")
    if dry_run:
        for item in news:
            print(f"[{item.topic}] {item.title[:280]} — {item.article or item.post} {news_tag(item)}")
        return
    for item in news:
        send_message(token, chat, item)
        history.append(fingerprint(item))
        save_history(state, history)
    if not existing and not news:
        save_history(state, history)


def watch(state, token, chat, dry_run):
    next_rss = 0
    while True:
        started = time.monotonic()
        check_rss = started >= next_rss
        if check_rss:
            next_rss = started + 15 * 60
        delay = 60
        try:
            run_batch(state, token, chat, dry_run, check_rss=check_rss)
        except TelegramRateLimit as error:
            print(error, file=sys.stderr)
            delay = max(delay, time.monotonic() - started + error.retry_after)
        except RuntimeError as error:
            print(error, file=sys.stderr)
        time.sleep(max(0, started + delay - time.monotonic()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="перевірити джерела без надсилання")
    parser.add_argument("--watch", action="store_true", help="перевіряти Telegram щохвилини")
    parser.add_argument("--state", type=Path, default=Path("state.json"))
    args = parser.parse_args()
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not args.dry_run and (not re.fullmatch(r"\d+:[\w-]+", token) or not chat):
        parser.error("вкажіть TELEGRAM_BOT_TOKEN і TELEGRAM_CHAT_ID")
    try:
        if args.watch:
            watch(args.state, token, chat, args.dry_run)
        else:
            run_batch(args.state, token, chat, args.dry_run)
    except RuntimeError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
