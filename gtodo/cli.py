#!/usr/bin/env python3
"""
gtodo — Add Google Tasks from a todo.txt-style line.

Tokens:
  (A) priority, due:YYYY-MM-DD | due:tomorrow | due:2025-10-05T17:00,
  in:3d / in:2w, weekdays (mon..sun), "next fri",
  +project tags, @context tags, list:List Name

Config (~/.config/gtodo/config.json):
{
  "client_secret_file": "/ABS/PATH/client_secret.json",
  "token_file": "/ABS/PATH/token.json",
  "default_tasklist": "Tasks"
}
"""
import argparse
import dataclasses
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Optional, List, Dict

from googleapiclient.discovery import build
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request

from dateutil import tz
from dateutil.parser import isoparse, parse as du_parse

APP_NAME = "gtodo"
SCOPES = ["https://www.googleapis.com/auth/tasks"]
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "gtodo" / "config.json"

@dataclasses.dataclass
class Config:
    client_secret_file: Path
    token_file: Path
    default_tasklist: str

    @staticmethod
    def load(path: Path = DEFAULT_CONFIG_PATH) -> "Config":
        if not path.exists():
            raise SystemExit(
                f"[{APP_NAME}] Missing config at {path}\n"
                "Create it with:\n"
                f"  mkdir -p {path.parent}\n"
                f"  tee {path} <<'JSON'\n"
                "{\n"
                '  \"client_secret_file\": \"/ABS/PATH/client_secret.json\",\n'
                '  \"token_file\": \"/ABS/PATH/token.json\",\n'
                '  \"default_tasklist\": \"Tasks\"\n'
                "}\n"
                "JSON\n"
            )
        with open(path, "r") as f:
            data = json.load(f)
        try:
            return Config(
                client_secret_file=Path(data["client_secret_file"]).expanduser(),
                token_file=Path(data["token_file"]).expanduser(),
                default_tasklist=str(data["default_tasklist"]),
            )
        except KeyError as e:
            raise SystemExit(f"[{APP_NAME}] Config missing key: {e} in {path}")

def get_creds(cfg: Config) -> Credentials:
    creds = None
    if cfg.token_file.exists():
        creds = Credentials.from_authorized_user_file(str(cfg.token_file), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(cfg.client_secret_file), SCOPES)
            creds = flow.run_local_server(port=0)
        cfg.token_file.parent.mkdir(parents=True, exist_ok=True)
        with open(cfg.token_file, "w") as f:
            f.write(creds.to_json())
    return creds

WEEKDAYS = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "weds": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
DUE_RE = re.compile(r"\bdue:([^\s]+)", re.IGNORECASE)
IN_RE = re.compile(r"\bin:(\d+)(d|w)", re.IGNORECASE)
LIST_RE = re.compile(r"\blist:([^\s].*?)(?=$|\s(?:\w+:|@\w+|\+\w+|\(.\)))", re.IGNORECASE)
PRIO_RE = re.compile(r"^\(([A-Z])\)\s+")
TAG_RE = re.compile(r"\+\w+")
CTX_RE = re.compile(r"@\w+")
NEXT_RE = re.compile(r"\bnext\s+([A-Za-z]+)", re.IGNORECASE)

@dataclasses.dataclass
class ParsedTodo:
    title: str
    due_iso: Optional[str]
    list_selector: Optional[str]
    tags: List[str]
    contexts: List[str]
    priority: Optional[str]
    leftovers_for_notes: List[str]

def to_rfc3339_all_day(d):
    # Build a timezone-aware datetime at local midnight and convert to UTC.
    # `d` may be a date or datetime. We expect callers to pass a date for
    # all-day semantics. For correctness across timezones we interpret the
    # date as local midnight then convert to Z (UTC) so Google Tasks shows
    # the intended date for the user.
    local_tz = tz.tzlocal()
    if isinstance(d, dt.datetime):
        # normalize to midnight of that datetime in its timezone (or local)
        dt_local = d.replace(hour=0, minute=0, second=0, microsecond=0,
                             tzinfo=(d.tzinfo or local_tz))
    else:
        # d is a date
        dt_local = dt.datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=local_tz)
    return dt_local.astimezone(tz.UTC).isoformat().replace("+00:00", "Z")

def parse_relative_due(token: str, today, tzinfo=None) -> Optional[str]:
    # If tzinfo is not provided, use the system local timezone so callers
    # don't need to supply a timezone explicitly.
    if tzinfo is None:
        tzinfo = tz.tzlocal()
    t = token.lower()
    if t in ("today",):
        return to_rfc3339_all_day(today)
    if t in ("tomorrow", "tmrw", "tmr"):
        return to_rfc3339_all_day(today + dt.timedelta(days=1))
    if t in WEEKDAYS:
        target = WEEKDAYS[t]
        days_ahead = (target - today.weekday()) % 7
        days_ahead = 7 if days_ahead == 0 else days_ahead
        return to_rfc3339_all_day(today + dt.timedelta(days=days_ahead))
    # First, try strict ISO parsing (isoparse). If that fails, fall back to
    # dateutil.parser.parse which accepts 12-hour formats like '5pm' or
    # '2025-10-01 5:00PM'. When using the fallback, use today's date as the
    # default so time-only values parse as the intended day.
    try:
        dt_parsed = isoparse(token)
    except Exception:
        try:
            default_dt = dt.datetime.combine(today, dt.time(0, 0))
            dt_parsed = du_parse(token, default=default_dt)
        except Exception:
            return None

    # If parse produced a datetime, ensure it is timezone-aware then convert
    # to UTC. If it produced a date, treat it as an all-day date.
    if isinstance(dt_parsed, dt.datetime):
        if dt_parsed.tzinfo is None:
            # attach local tz
            dt_parsed = dt_parsed.replace(tzinfo=tzinfo)
        # Preserve the original/local offset in the outgoing payload so
        # Google Tasks displays the local time as entered. If the tz is
        # actually UTC, normalize to Z for cleanliness.
        try:
            if dt_parsed.utcoffset() == dt.timedelta(0):
                return dt_parsed.astimezone(tz.UTC).isoformat().replace("+00:00", "Z")
        except Exception:
            # fall back to default behavior
            pass
        return dt_parsed.isoformat()
    else:
        return to_rfc3339_all_day(dt_parsed)

def parse_next_weekday(m, today, tzinfo=None) -> Optional[str]:
    # Default to system local timezone when tzinfo isn't supplied.
    if tzinfo is None:
        tzinfo = tz.tzlocal()
    wd = m.group(1).lower()
    if wd in WEEKDAYS:
        target = WEEKDAYS[wd]
        days_ahead = ((target - today.weekday()) % 7) or 7
        return to_rfc3339_all_day(today + dt.timedelta(days=days_ahead))
    return None

def parse_todo_line(line: str, now: Optional[dt.datetime] = None) -> ParsedTodo:
    if now is None:
        now = dt.datetime.now(tz=tz.tzlocal())
    today = now.date()
    local_tz = now.tzinfo

    raw = line.strip()
    prio = None
    mprio = PRIO_RE.match(raw)
    if mprio:
        prio = mprio.group(1)
        raw = PRIO_RE.sub("", raw, count=1)

    # Note: list selection is no longer parsed from the line. The user
    # will be prompted interactively for which task list to use (or the
    # default will be used). This allows list titles that contain spaces.
    list_selector = None

    due_iso = None
    mdue = DUE_RE.search(raw)
    if mdue:
        token = mdue.group(1)
        due_iso = parse_relative_due(token, today, local_tz)
        if due_iso:
            raw = DUE_RE.sub("", raw, count=1)

    minrel = IN_RE.search(raw)
    if minrel and not due_iso:
        n = int(minrel.group(1))
        unit = minrel.group(2).lower()
        delta = dt.timedelta(days=n if unit == "d" else n * 7)
        due_iso = to_rfc3339_all_day(today + delta)
        raw = IN_RE.sub("", raw, count=1)

    mnext = NEXT_RE.search(raw)
    if mnext and not due_iso:
        ndue = parse_next_weekday(mnext, today, local_tz)
        if ndue:
            due_iso = ndue
            raw = NEXT_RE.sub("", raw, count=1)

    tags = TAG_RE.findall(raw)
    contexts = CTX_RE.findall(raw)
    raw_clean = TAG_RE.sub("", raw)
    raw_clean = CTX_RE.sub("", raw_clean)
    title = " ".join(raw_clean.split()).strip() or "(no title)"

    leftovers = []
    if prio:
        leftovers.append(f"priority: ({prio})")
    if tags:
        leftovers.append("projects: " + " ".join(tags))
    if contexts:
        leftovers.append("contexts: " + " ".join(contexts))
    if mdue and not due_iso:
        leftovers.append(f"unparsed_due:{mdue.group(1)}")

    return ParsedTodo(
        title=title,
        due_iso=due_iso,
        list_selector=list_selector,
        tags=tags,
        contexts=contexts,
        priority=prio,
        leftovers_for_notes=leftovers,
    )

def resolve_tasklist_id(service, selector: str) -> Optional[str]:
    page_token = None
    while True:
        resp = service.tasklists().list(maxResults=100, pageToken=page_token).execute()
        items = resp.get("items", [])
        for it in items:
            if it.get("id") == selector:
                return it["id"]
        for it in items:
            if it.get("title", "").strip().lower() == selector.strip().lower():
                return it["id"]
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    return None

def ensure_default_tasklist_id(service, default_selector: str) -> str:
    tid = resolve_tasklist_id(service, default_selector)
    if tid:
        return tid
    resp = service.tasklists().list(maxResults=1).execute()
    items = resp.get("items", [])
    if not items:
        raise SystemExit(f"[{APP_NAME}] No task lists available in your account.")
    return items[0]["id"]

def add_task(service, tasklist_id: str, todo: ParsedTodo, extra_notes: Optional[str] = None, top: bool = False):
    # Build the request body and perform the insert/move operations.
    body = build_task_body(todo, extra_notes)

    result = service.tasks().insert(tasklist=tasklist_id, body=body).execute()
    if top and "id" in result:
        service.tasks().move(tasklist=tasklist_id, task=result["id"], previous=None).execute()
    return result


def build_task_body(todo: ParsedTodo, extra_notes: Optional[str] = None) -> Dict[str, object]:
    """Return the dict that will be sent to Google Tasks for this todo.

    This helper exists so the caller (main) can pretty-print the exact
    payload and ask the user for confirmation before sending it.
    """
    notes_parts = []
    if extra_notes:
        notes_parts.append(extra_notes.strip())
    if todo.leftovers_for_notes:
        notes_parts.append("\n".join(todo.leftovers_for_notes))
    notes = "\n".join([p for p in notes_parts if p]).strip() or None

    body: Dict[str, object] = {"title": todo.title}
    if notes:
        body["notes"] = notes
    if todo.due_iso:
        body["due"] = todo.due_iso
    if todo.priority and todo.priority.upper() == "A":
        body["title"] = f"⭐ {body['title']}"
    return body

def main(argv=None):
    p = argparse.ArgumentParser(description="Add a Google Task from a todo.txt-style line.")
    p.add_argument("line", nargs="+", help="The todo.txt-style entry (quote if it has spaces)")
    p.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to config JSON")
    p.add_argument("--list", help="Override list (title or ID), same as list:NAME in line")
    p.add_argument("--notes", help="Extra notes to attach")
    p.add_argument("--top", action="store_true", help="Place the task at the top of the list")
    p.add_argument("--dry-run", action="store_true", help="Parse only; do not call the API")
    p.add_argument("--yes", "-y", action="store_true", help="Don't prompt; assume yes for API operations (non-interactive)")
    args = p.parse_args(argv)

    cfg = Config.load(Path(args.config))
    creds = get_creds(cfg)
    service = build("tasks", "v1", credentials=creds, cache_discovery=False)

    line = " ".join(args.line)
    todo = parse_todo_line(line)

    # Determine which task list to use. Preference order:
    # 1) --list argument, 2) todo.list_selector (deprecated), 3) interactive prompt, 4) default from config
    selector = args.list or todo.list_selector

    if not selector and sys.stdin.isatty() and not args.yes:
        # Interactive selection: list available lists and prompt the user.
        resp = service.tasklists().list(maxResults=100).execute()
        items = resp.get("items", [])
        print("Select a task list (hit Enter to use default: {0}):".format(cfg.default_tasklist))
        for i, it in enumerate(items, start=1):
            print(f"  {i}. {it.get('title')}")
        try:
            choice = input("Enter number or title (or Enter Blank for Default): ").strip()
        except EOFError:
            choice = ""
        if not choice:
            selector = cfg.default_tasklist
        else:
            # If numeric, pick from the listed items
            if choice.isdigit():
                idx = int(choice) - 1
                if 0 <= idx < len(items):
                    selector = items[idx].get("id")
                else:
                    selector = choice
            else:
                selector = choice

    selector = selector or cfg.default_tasklist
    tasklist_id = resolve_tasklist_id(service, selector)
    if not tasklist_id:
        tasklist_id = ensure_default_tasklist_id(service, cfg.default_tasklist)
        print(f"[{APP_NAME}] Warning: could not find list '{selector}', using default.", file=sys.stderr)

    if args.dry_run:
        print(json.dumps(dataclasses.asdict(todo), indent=2))
        print(f"tasklist_id: {tasklist_id}")
        return 0

    # If the parser found a due: token but couldn't parse it, record it
    # in leftovers_for_notes as 'unparsed_due:...'. Don't proceed by
    # default — require the explicit --yes flag to force adding such a
    # task (avoid accidental additions with malformed dates).
    unparsed_due_tokens = [s.split(':', 1)[1] for s in todo.leftovers_for_notes if s.startswith('unparsed_due:')]
    if unparsed_due_tokens and not args.yes:
        print(f"[{APP_NAME}] Error: could not parse due token(s): {', '.join(unparsed_due_tokens)}")
        print("Please correct the date format or add --yes to force adding without a parsed due.")
        return 3

    # Build the body so we can show the exact processed payload to the user
    body = build_task_body(todo, extra_notes=args.notes)
    print("Processed task JSON:")
    print(json.dumps(body, indent=2))
    # Confirm before sending. If --yes provided, skip prompt. If stdin is not
    # a TTY and --yes is not provided, abort to avoid blocking in pipelines.
    if not args.yes:
        if not sys.stdin.isatty():
            print("Non-interactive stdin detected. Use --yes to confirm or run with --dry-run to inspect.")
            return 2
        try:
            resp = input("Add this task to Google Tasks? [y/N]: ")
        except EOFError:
            resp = "n"
        if resp.strip().lower() not in ("y", "yes"):
            print("Aborted. Task not added.")
            return 0

    result = add_task(service, tasklist_id, todo, extra_notes=args.notes, top=args.top)
    print(f"✓ Added: {result.get('title')}")
    if todo.due_iso:
        print(f"  due: {todo.due_iso}")
    print(f"  list: {selector} (id: {tasklist_id})")
    print(f"  id: {result.get('id')}")
    print("Open: https://tasks.google.com")
    return 0

if __name__ == "__main__":
    sys.exit(main())

