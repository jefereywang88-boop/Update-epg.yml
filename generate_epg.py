from datetime import date, datetime, timedelta
import re
import time
from urllib.parse import parse_qs, urljoin, urlparse
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests

# Configure channels here (each channel can use its own local timezone)
CHANNELS = [
    {
        "id": "WOWTV",
        "name": "CA| WOWTV",
        "url": "https://www.ontvtonight.com/ca/guide/listings/channel/305618362/wowtv-hdtv-canada.html",
        "tz": "America/Vancouver",
    },
    # Add more channels anytime using the same format:
    # {
    #     "id": "example-channel.ca",
    #     "name": "Example Channel",
    #     "url": "https://www.ontvtonight.com/ca/guide/listings/channel/CHANNEL_ID/slug.html",
    #     "tz": "America/Vancouver",
    # },
]

DEFAULT_TZ = "America/Vancouver"
REQUEST_DELAY_SEC = 1.0  # Polite delay between page requests
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    )
}


def parse_start_time(base_date: date, time_text: str, tz: ZoneInfo) -> datetime:
    cleaned = re.sub(r"\s+", " ", time_text.strip().lower())
    parsed = datetime.strptime(cleaned, "%I:%M %p")
    return datetime(
        base_date.year,
        base_date.month,
        base_date.day,
        parsed.hour,
        parsed.minute,
        tzinfo=tz,
    )


def format_xmltv_dt(dt: datetime) -> str:
    return dt.strftime("%Y%m%d%H%M%S")


def fetch_soup(session: requests.Session, url: str) -> BeautifulSoup:
    resp = session.get(url, headers=HEADERS, timeout=20)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def discover_day_urls(soup: BeautifulSoup, base_url: str, tz: ZoneInfo) -> dict[date, str]:
    """Find all available daily schedule URLs (?dt=YYYY-MM-DD) from the channel page."""
    today_local = datetime.now(tz).date()
    day_urls: dict[date, str] = {today_local: base_url}

    for a_tag in soup.find_all("a", href=True):
        full_url = urljoin(base_url, a_tag["href"])
        parsed = urlparse(full_url)
        dt_values = parse_qs(parsed.query).get("dt")
        if dt_values:
            try:
                target_date = date.fromisoformat(dt_values[0])
                day_urls[target_date] = f"{base_url}?dt={target_date.isoformat()}"
                continue
            except ValueError:
                pass

        # Fallback: parse visible tab text like "Monday 07 December 2026"
        label = re.sub(r"\s+", " ", a_tag.get_text(" ", strip=True))
        try:
            parsed_label_date = datetime.strptime(label, "%A %d %B %Y").date()
            day_urls[parsed_label_date] = full_url
        except ValueError:
            continue

    # If extra tabs are rendered via JS or not in <a> tags, probe today + next 6 days
    if len(day_urls) == 1:
        for offset in range(1, 7):
            d = today_local + timedelta(days=offset)
            day_urls[d] = f"{base_url}?dt={d.isoformat()}"

    return dict(sorted(day_urls.items()))


def parse_schedule_table(
    soup: BeautifulSoup, schedule_date: date, tz: ZoneInfo
) -> list[tuple[datetime, str]]:
    slots: list[tuple[datetime, str]] = []
    for row in soup.select("table tr"):
        cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
        if len(cells) < 2:
            continue
        time_str, title = cells[0], cells[1]
        if not re.match(r"^\d{1,2}:\d{2}\s*[ap]m$", time_str.strip(), re.I):
            continue
        if not title:
            continue
        slots.append((parse_start_time(schedule_date, time_str, tz), title))
    return slots


def fetch_channel_slots(
    session: requests.Session, channel_cfg: dict
) -> list[tuple[datetime, str]]:
    base_url = channel_cfg["url"]
    tz = ZoneInfo(channel_cfg.get("tz", DEFAULT_TZ))

    first_soup = fetch_soup(session, base_url)
    day_urls = discover_day_urls(first_soup, base_url, tz)

    today_local = datetime.now(tz).date()
    all_slots: list[tuple[datetime, str]] = []

    for idx, (target_date, url) in enumerate(day_urls.items()):
        # Skip stale dates older than yesterday
        if target_date < today_local - timedelta(days=1):
            continue

        if idx == 0 and url == base_url:
            soup = first_soup
        else:
            time.sleep(REQUEST_DELAY_SEC)
            try:
                soup = fetch_soup(session, url)
            except requests.RequestException as exc:
                print(f"Warning: failed fetching {url}: {exc}")
                continue

        day_slots = parse_schedule_table(soup, target_date, tz)
        all_slots.extend(day_slots)

    # Deduplicate by start timestamp and sort chronologically across all days
    deduped = {start_dt: title for start_dt, title in all_slots}
    return sorted(deduped.items(), key=lambda item: item[0])


def build_xmltv(
    channels_data: list[tuple[dict, list[tuple[datetime, str]]]]
) -> ET.ElementTree:
    tv = ET.Element(
        "tv",
        {
            "generator-info-name": "MultiChannel-GitHub-EPG",
            "source-info-url": "https://www.ontvtonight.com/ca/guide/listings/channel/305618362/wowtv-hdtv-canada.html",
        },
    )

    # Write all <channel> entries first per XMLTV spec
    for channel_cfg, _ in channels_data:
        channel_el = ET.SubElement(tv, "channel", {"id": channel_cfg["id"]})
        dn_el = ET.SubElement(channel_el, "display-name")
        dn_el.text = channel_cfg["name"]

    # Write <programme> entries across all scraped days
    for channel_cfg, slots in channels_data:
        channel_id = channel_cfg["id"]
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
                    "channel": channel_id,
                },
            )
            title_el = ET.SubElement(prog_el, "title", {"lang": "en"})
            title_el.text = title

    return ET.ElementTree(tv)


def main():
    channels_data = []
    with requests.Session() as session:
        for channel_cfg in CHANNELS:
            slots = fetch_channel_slots(session, channel_cfg)
            if not slots:
                print(f"Warning: No schedule rows parsed for {channel_cfg['name']}")
                continue
            print(f"Parsed {len(slots)} programmes for {channel_cfg['name']}")
            channels_data.append((channel_cfg, slots))

    if not channels_data:
        raise RuntimeError("No schedule rows parsed from any configured channel.")

    tree = build_xmltv(channels_data)
    ET.indent(tree, space="  ")
    tree.write("epg.xml", encoding="utf-8", xml_declaration=True)
    total_progs = sum(len(slots) for _, slots in channels_data)
    print(f"Wrote {total_progs} total programmes across {len(channels_data)} channel(s) to epg.xml")


if __name__ == "__main__":
    main()
