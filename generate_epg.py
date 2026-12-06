from datetime import datetime, timedelta
import re
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests

URL = "https://www.ontvtonight.com/ca/guide/listings/channel/615548249/wowtv-canada.html"
CHANNEL_ID = "wowtv-canada.ca"
CHANNEL_NAME = "WOWTV (Canada)"
SOURCE_TZ = ZoneInfo("America/Toronto")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}


def parse_start_time(base_date, time_text):
    cleaned = re.sub(r"\s+", " ", time_text.strip().lower())
    parsed = datetime.strptime(cleaned, "%I:%M %p")
    return datetime(
        base_date.year,
        base_date.month,
        base_date.day,
        parsed.hour,
        parsed.minute,
        tzinfo=SOURCE_TZ,
    )


def format_xmltv_dt(dt):
    return dt.strftime("%Y%m%d%H%M%S %z")


def fetch_slots():
    resp = requests.get(URL, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    today_source = datetime.now(SOURCE_TZ).date()
    slots = []

    for row in soup.select("table tr"):
        cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
        if len(cells) < 2:
            continue
        time_str, title = cells[0], cells[1]
        if not re.match(r"^\d{1,2}:\d{2}\s*[ap]m$", time_str.strip(), re.I):
            continue
        if not title:
            continue
        slots.append((parse_start_time(today_source, time_str), title))

    slots.sort(key=lambda item: item[0])
    return slots


def build_xmltv(slots):
    tv = ET.Element(
        "tv",
        {
            "generator-info-name": "WOWTV-GitHub-EPG",
            "source-info-url": URL,
        },
    )

    channel_el = ET.SubElement(tv, "channel", {"id": CHANNEL_ID})
    dn_el = ET.SubElement(channel_el, "display-name")
    dn_el.text = CHANNEL_NAME

    for idx, (start_dt, title) in enumerate(slots):
        if idx + 1 < len(slots) and slots[idx + 1][0] > start_dt:
            stop_dt = slots[idx + 1][0]
        else:
            stop_dt = start_dt + timedelta(minutes=30)

        prog_el = ET.SubElement(
            tv,
            "programme",
            {
                "start": format_xmltv_dt(start_dt),
                "stop": format_xmltv_dt(stop_dt),
                "channel": CHANNEL_ID,
            },
        )
        title_el = ET.SubElement(prog_el, "title", {"lang": "en"})
        title_el.text = title

    return ET.ElementTree(tv)


def main():
    slots = fetch_slots()
    if not slots:
        raise RuntimeError("No schedule rows parsed from WOWTV page.")

    tree = build_xmltv(slots)
    ET.indent(tree, space="  ")
    tree.write("epg.xml", encoding="utf-8", xml_declaration=True)
    print(f"Wrote {len(slots)} programmes to epg.xml")


if __name__ == "__main__":
    main()
