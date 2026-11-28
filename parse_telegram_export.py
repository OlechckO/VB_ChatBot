"""
Parse Telegram HTML export files into chat_history.json.
Run this first, then run import_history.py.

Usage:
  python parse_telegram_export.py messages.html messages2.html messages3.html ...
  python parse_telegram_export.py messages*.html
"""

import sys
import re
import json
from bs4 import BeautifulSoup


def parse_file(filepath: str) -> list:
    print(f"  Parsing {filepath}...")
    with open(filepath, encoding='utf-8') as f:
        soup = BeautifulSoup(f.read(), 'html.parser')

    messages = []
    current_date = None
    current_topic = "general"

    for div in soup.find_all('div', class_=True):
        classes = div.get('class', [])

        # Service messages — date separators and topic changes
        if 'message' in classes and 'service' in classes:
            body = div.find('div', class_='body')
            if body:
                text = body.get_text(strip=True)
                if re.match(r'^\d{1,2} \w+ \d{4}$', text):
                    current_date = text
                if 'topic' in text.lower():
                    topic_match = re.search(r'[«\"](.+?)[»\"]', text)
                    if topic_match:
                        t = topic_match.group(1).lower()
                        if 'announce' in t or 'анонс' in t:
                            current_topic = 'announcements'
                        elif 'полезно' in t or 'helpful' in t:
                            current_topic = 'helpful_info'
                        elif 'фотк' in t or 'photo' in t or 'видос' in t:
                            current_topic = 'photos_videos'
                        elif 'болталк' in t or 'general' in t or 'chat' in t:
                            current_topic = 'general_chat'
            continue

        # User messages
        if 'message' in classes and 'default' in classes:
            name_div  = div.find('div', class_='from_name')
            text_div  = div.find('div', class_='text')
            date_div  = div.find('div', class_='date')

            if not text_div:
                continue

            author    = name_div.get_text(strip=True) if name_div else 'Unknown'
            text      = text_div.get_text(separator=' ', strip=True)
            timestamp = date_div.get('title', '') if date_div else ''

            # Skip empties, media placeholders, very short messages
            skip_texts = {'', 'sticker', 'photo', 'video', 'voice message',
                          'animation', 'gif', 'audio', 'document', 'poll'}
            if not text or len(text) < 6 or text.lower().strip() in skip_texts:
                continue

            messages.append({
                'author':    author,
                'text':      text[:1500],
                'timestamp': timestamp,
                'date':      current_date,
                'topic':     current_topic,
            })

    return messages


def main():
    files = sys.argv[1:]
    if not files:
        print("Usage: python parse_telegram_export.py messages.html [messages2.html ...]")
        sys.exit(1)

    all_messages = []
    for f in files:
        msgs = parse_file(f)
        all_messages.extend(msgs)
        print(f"    → {len(msgs)} messages")

    output = "chat_history.json"
    with open(output, 'w', encoding='utf-8') as f:
        json.dump(all_messages, f, ensure_ascii=False, indent=2)

    print(f"\n✅ Parsed {len(all_messages)} total messages → {output}")
    print("Now run: python import_history.py chat_history.json")


if __name__ == "__main__":
    main()
