#!/usr/bin/env python3
"""Mechanical helpers for the workstreams skill. Standard library only.

Run with `python3 -I ws.py <command>`. Commands:

  where                     print the threads folder, this host, the merge host and where each came from
  threads-dir | host | merge-host
                            print just that value (used by nightly.sh)
  init [--merge-host H]     create the threads folder layout, config file and DASHBOARD.md (never overwrites)
  new AREA/SLUG --title T [--repo R]... [--branch B]...
                            create a handoff from the template
  list [--json]             list workstreams with the fields used for matching
  match [--cwd DIR]         rank workstreams for the repo and branch of DIR (default: the current folder)
  summarize ID...           compact summary of local sessions (an 8-character id prefix is enough)
  sessions                  rescan this host's sessions and rewrite hosts/<host>/sessions.{json,md}
  digest [--since ISO]      write hosts/<host>/digest-<date>.md for sessions active since the last run
  pending                   print digests not yet merged, one path per line
  mark-merged PATH...       record digests as merged
  index                     check PRs, refresh flags in each handoff's header, rewrite INDEX.md
  proposals [--days 14] [--json]
                            list groups of recent unassigned sessions that look like one workstream
  propose [--days 14]       create a status: proposed handoff for each of those groups (merge host only)
  unfilled                  print proposed handoffs whose `next` is still empty, one path per line
"""
import argparse, collections, datetime, glob, hashlib, json, os, re, socket, subprocess, sys, tempfile

HOME = os.path.expanduser("~")
DEFAULT_THREADS = os.path.join(
    HOME, "Library/Mobile Documents/iCloud~md~obsidian/Documents/Primary Vault/Work/Agent/Threads")
CONFIG_FILE = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "ai-config", "threads")
PROJECTS = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR", os.path.join(HOME, ".claude")), "projects")
HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = os.path.join(HERE, "..", "templates")

STALE_DAYS = 14
RESERVED = {"hosts", "templates"}
UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
PREFIX_RE = re.compile(r"`([0-9a-f]{8})`")  # an 8-character session id prefix written in backticks
# The body's "## Sessions" section, up to the next level 1 or 2 heading. Only ids in it count as listed, so an id
# quoted elsewhere (in Status, or in a proposal's Evidence) never takes that session from its real handoff.
SESSIONS_RE = re.compile(r"^## Sessions[ \t]*$(.*?)(?=^#{1,2} |\Z)", re.M | re.S)
# A Sessions-list entry: `<id or 8-char prefix>` (<host>, <last active time folded in>)
FOLDED_RE = re.compile(r"`([0-9a-f]{8}(?:-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?)`\s*\(\s*[^,()]+,\s*"
                       r"(\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?Z?)?)\s*\)")
RESUME_GRACE = datetime.timedelta(minutes=30)  # covers the tail of the session that did the save
STATUS_RE = re.compile(r"^(result|needs input|failed):\s*(.*)", re.I | re.M)
SHARED_BRANCH = re.compile(r"^(main|master|develop|HEAD|release/.*|worktree-.*)$")
WT_RE = re.compile(r"^(.*?)/\.claude/worktrees/([^/]+)")
PR_URL_RE = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
# Header keys only `ws.py index` writes. `checked` is no longer written; index removes it from older handoffs.
MACHINE_KEYS = ("pr_summary", "flags", "checked")
# Lifecycle: automation creates `proposed`; only the person moves a handoff to open, parked, done or dismissed.
STATUS_ORDER = {"open": 0, "proposed": 1, "parked": 2, "done": 3, "dismissed": 4}
FLAGGED = ("open", "proposed")  # statuses that get the stale and prs-all-merged flags
CLOSED = ("done", "dismissed")  # statuses that never match new sessions, only the ones they list
CACHE_FORMAT = 2  # bump when describe() changes, so cached sessions.json entries are parsed again
PR_GROUP_MAX = 3  # a session mentioning more PRs than this (a PR list or review) does not group by PR
PROPOSE_DAYS = 14


# ---------- configuration ----------

def threads_dir():
    if os.environ.get("AGENT_THREADS_HOME"):
        return os.path.expanduser(os.environ["AGENT_THREADS_HOME"]), "$AGENT_THREADS_HOME"
    if os.path.isfile(CONFIG_FILE):
        for line in open(CONFIG_FILE):
            line = line.strip()
            if line and not line.startswith("#"):
                return os.path.expanduser(line), CONFIG_FILE
    return DEFAULT_THREADS, "default"


def host():
    if os.environ.get("AGENT_THREADS_HOST"):
        return os.environ["AGENT_THREADS_HOST"]
    try:
        name = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except Exception:
        name = ""
    return (name or socket.gethostname().split(".")[0]).lower()


_machine = None


def machine_id():
    """A short hash of this Mac's hardware UUID, or "" when it cannot be read."""
    global _machine
    if _machine is None:
        try:
            out = subprocess.run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True,
                                 timeout=5).stdout
        except Exception:
            out = ""
        m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', out)
        _machine = hashlib.sha1(m.group(1).encode()).hexdigest()[:16] if m else ""
    return _machine


def host_dir(root, me):
    """hosts/<me>, claimed for this machine on first use. Two Macs with the same host name would otherwise share
    it: each would overwrite the other's session cache, and digests would skip sessions by the other's last-run."""
    hdir = os.path.join(root, "hosts", me)
    os.makedirs(hdir, exist_ok=True)
    mine = machine_id()
    if mine:
        path = os.path.join(hdir, ".machine")
        owner = open(path).read().strip() if os.path.isfile(path) else ""
        if not owner:
            write_text(path, mine + "\n")
        elif owner != mine:
            sys.exit(f"hosts/{me} belongs to another machine with the same host name.\n"
                     f"Set AGENT_THREADS_HOST to a different name on this one, or, if this machine replaced that one, "
                     f"delete {path}.")
    return hdir


def conf(root):
    """Shared settings stored in the threads folder itself, as key=value lines."""
    out = {}
    path = os.path.join(root, ".workstreams.conf")
    if os.path.isfile(path):
        for line in open(path):
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def merge_host(root):
    return conf(root).get("merge_host", "")


# ---------- handoff files (restricted YAML header: key: value and key: [a, b]) ----------

def parse_value(v):
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        return [parse_value(x) for x in re.findall(r'\s*"(?:[^"\\]|\\.)*"|\s*\'(?:[^\']|\'\')*\'|[^,]+', inner)] if inner else []
    if len(v) >= 2 and v[0] == v[-1] == '"':
        try:
            return json.loads(v)
        except Exception:
            return v[1:-1]
    if len(v) >= 2 and v[0] == v[-1] == "'":
        return v[1:-1].replace("''", "'")  # YAML single quotes escape ' as ''
    return v


def format_value(v):
    if isinstance(v, list):
        return "[" + ", ".join(format_value(x) for x in v) + "]"
    v = "" if v is None else str(v)
    if v == "" or re.search(r"[:#\[\],\"']|^\s|\s$|^[-?!&*|>%@`]", v):
        return json.dumps(v) if v else '""'
    return v


KEY_RE = re.compile(r"^([A-Za-z_][\w-]*):(.*)$")
ITEM_RE = re.compile(r"^\s+-\s+(.*)$")


def read_doc(path):
    """Return (header, body, problems). Problems lists header lines this parser does not understand;
    callers must not rewrite a header that has any, or those lines would be lost."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if not text.startswith("---\n"):
        return {}, text, []
    end = text.find("\n---", 4)
    if end == -1:
        return {}, text, []
    fm, problems, key = {}, [], None
    for line in text[4:end].splitlines():
        m, item = KEY_RE.match(line), ITEM_RE.match(line)
        if m:
            key = m.group(1)
            fm[key] = parse_value(m.group(2)) if m.group(2).strip() else []
        elif item and key and isinstance(fm.get(key), list):
            fm[key].append(parse_value(item.group(1)))  # YAML block list: "key:" then "  - item"
        elif line.strip() and not line.lstrip().startswith("#"):
            problems.append(line)
    # A bare "key:" with no items stays an empty list; every header field treats that the same as "".
    body = text[end + 4:]
    return fm, body[1:] if body.startswith("\n") else body, problems


def write_doc(path, fm, body):
    head = "\n".join(f"{k}: {format_value(v)}" for k, v in fm.items())
    write_text(path, f"---\n{head}\n---\n{body}")


def set_machine_keys(path, values):
    """Replace ws.py's own header keys (MACHINE_KEYS) with `values`, keeping every other line byte for byte,
    comments and block lists included. Writes nothing when the result is unchanged; returns whether it wrote.
    Call only on a file whose header read_doc parsed without problems."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    end = text.find("\n---", 4)
    new = [f"{k}: {format_value(v)}" for k, v in values.items()]
    out, dropping = [], False
    for line in text[4:end].split("\n"):
        m = KEY_RE.match(line)
        if m:
            dropping = m.group(1) in MACHINE_KEYS
            if dropping:  # the new keys go where the first old one was
                out, new = out + new, []
                continue
        elif dropping and ITEM_RE.match(line):
            continue  # a block-list item of a key being replaced
        else:
            dropping = False
        out.append(line)
    result = "---\n" + "\n".join(out + new) + text[end:]
    if result == text:
        return False
    write_text(path, result)
    return True


def as_list(v):
    if v in (None, ""):
        return []
    return v if isinstance(v, list) else [v]


def scalar(v):
    """A header value as one string: a bare `key:` parses as [], and a person may write `status: [open]`."""
    if isinstance(v, list):
        return ", ".join(str(x) for x in v)
    return "" if v is None else str(v)


def workstreams(root):
    out = []
    for path in sorted(glob.glob(os.path.join(glob.escape(root), "*", "*.md"))):
        area = os.path.basename(os.path.dirname(path))
        if area in RESERVED or area.startswith((".", "_")):
            continue
        fm, body, problems = read_doc(path)
        if "status" not in fm:
            continue
        listed = "\n".join(m.group(1) for m in SESSIONS_RE.finditer(body))
        out.append(dict(id=f"{area}/{os.path.basename(path)[:-3]}", path=path, fm=fm, body=body, problems=problems,
                        status=scalar(fm["status"]).strip() or "open",
                        sessions=set(UUID_RE.findall(listed)) | set(PREFIX_RE.findall(listed)),
                        folded=dict(FOLDED_RE.findall(listed)),
                        repos=[r.lower() for r in as_list(fm.get("repos"))],
                        branches=as_list(fm.get("branches")), prs=as_list(fm.get("prs"))))
    return out


# ---------- sessions ----------

def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text")
    return ""


def user_text(o):
    # A compaction summary is boilerplate the person did not type ("This session is being continued...").
    if o.get("type") != "user" or o.get("isMeta") or o.get("isSidechain") or o.get("isCompactSummary") \
            or o.get("isVisibleInTranscriptOnly"):
        return None
    c = o.get("message", {}).get("content")
    if isinstance(c, list) and any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c):
        return None
    t = text_of(c).strip()
    if not t or t.startswith("<") or t.startswith("[SYSTEM"):
        return None
    return t


def parse_session(path, full=False):
    s = dict(id=os.path.basename(path)[:-6], cwds=[], branches=[], title=None, prompts=[], end=None,
             status=None, status_text="", answered=True, interrupted=False, pr_refs=[], files=[],
             final_reply="", fork=None)
    custom = False
    last_reply = ""
    for line in open(path, errors="ignore"):
        try:
            o = json.loads(line)
        except Exception:
            continue
        if o.get("isSidechain"):
            continue
        t = o.get("type")
        if o.get("timestamp"):
            s["end"] = o["timestamp"]
        if o.get("cwd") and (not s["cwds"] or s["cwds"][-1] != o["cwd"]):
            s["cwds"].append(o["cwd"])
        if o.get("gitBranch") and (not s["branches"] or s["branches"][-1] != o["gitBranch"]):
            s["branches"].append(o["gitBranch"])
        if t == "custom-title" and o.get("customTitle"):
            s["title"], custom = o["customTitle"], True
        elif t in ("ai-title", "agent-name") and not custom:
            s["title"] = o.get("aiTitle") or o.get("agentName") or s["title"]
        if t == "user" and o.get("isCompactSummary") and not s["fork"]:
            s["fork"] = o.get("uuid")  # a session continued after compaction starts here
        p = user_text(o)
        if p is not None:
            if p.startswith("[Request interrupted"):
                s["interrupted"] = True
                continue
            if not s["fork"]:
                s["fork"] = o.get("uuid")
            s["prompts"].append(p if full else p[:400])
            s["answered"] = s["interrupted"] = False
            last_reply = ""
        elif t == "assistant":
            content = o.get("message", {}).get("content")
            tx = text_of(content)
            if tx.strip():
                last_reply, s["answered"] = tx, True
                for repo, n in PR_URL_RE.findall(tx):
                    ref = f"{repo.lower()}#{n}"
                    if ref not in s["pr_refs"]:
                        s["pr_refs"].append(ref)
            if full and isinstance(content, list):
                for x in content:
                    if isinstance(x, dict) and x.get("type") == "tool_use":
                        fp = (x.get("input") or {}).get("file_path")
                        if fp and x.get("name") in ("Edit", "Write", "NotebookEdit") and fp not in s["files"]:
                            s["files"].append(fp)
    m = list(STATUS_RE.finditer(last_reply))
    if m:
        s["status"], s["status_text"] = m[-1].group(1).lower(), m[-1].group(2).strip()
    s["final_reply"] = last_reply.strip()
    return s


def session_files():
    return glob.glob(os.path.join(glob.escape(PROJECTS), "*", "*.jsonl"))


def find_session(prefix):
    hits = [p for p in session_files() if os.path.basename(p).startswith(prefix)]
    return hits[0] if len(hits) == 1 else None


_remote_cache = {}


def github_repo(root):
    if root not in _remote_cache:
        name = None
        if root and os.path.isdir(root):
            url = subprocess.run(["git", "-C", root, "remote", "get-url", "origin"], capture_output=True,
                                 text=True, timeout=10).stdout.strip()
            m = re.search(r"github\.com[:/](.+?)(?:\.git)?/?$", url)
            name = m.group(1).lower() if m else None
        _remote_cache[root] = name
    return _remote_cache[root]


def describe(s):
    """Fields derived from a parsed session that matching and digests need."""
    start = s["cwds"][0] if s["cwds"] else ""
    wts = [m for m in (WT_RE.match(c) for c in s["cwds"]) if m]
    root = wts[-1].group(1) if wts else WT_RE.sub(r"\1", start)
    # Every non-shared branch the session ran on, including the one it started on: a branch listed in a
    # handoff is a matching signal even when the session did not create it.
    owned = s["branches"]
    repo_full = github_repo(root)
    return dict(id=s["id"], title=s["title"] or (s["prompts"][0][:70] if s["prompts"] else ""),
                start_dir=start, repo=repo_full.split("/")[-1] if repo_full else None, repo_full=repo_full,
                owned_branches=list(dict.fromkeys(b for b in owned if not SHARED_BRANCH.match(b))),
                pr_refs=s["pr_refs"], end=s["end"], prompts=len(s["prompts"]),
                last_prompt=(s["prompts"][-1] if s["prompts"] else "")[:300],
                status=s["status"], status_text=s["status_text"][:300],
                waiting=s["status"] == "needs input" or (not s["answered"] and not s["interrupted"]),
                final_excerpt=s["final_reply"][-1200:],
                # The uuid of the first prompt line: forks and resumed copies keep it, unrelated sessions never share it.
                fork=s.get("fork"), format=CACHE_FORMAT)


def listed_in(entry, wss):
    for ws in wss:
        if entry["id"] in ws["sessions"] or entry["id"][:8] in ws["sessions"]:
            return ws["id"]
    return None


def fork_owners(entries, wss):
    """Map each fork key to the one handoff that lists a session with that key. A key listed in two handoffs
    is left out, so its other forks stay unassigned with no guess."""
    owners = {}
    for e in entries:
        wid = listed_in(e, wss) if e.get("fork") else None
        if wid:
            owners.setdefault(e["fork"], set()).add(wid)
    return {k: v.pop() for k, v in owners.items() if len(v) == 1}


def assign(entry, wss, forks=None):
    """Pick the workstream for one session: listed in a handoff, a fork of a listed session, then PR, then repo
    and branch. `forks` comes from fork_owners. Listing and forks count for handoffs of any status."""
    wid = listed_in(entry, wss)
    if wid:
        return wid, [], "listed"
    if forks and entry.get("fork") in forks:
        return forks[entry["fork"]], [], "fork"
    live = [ws for ws in wss if ws["status"] not in CLOSED]
    by_pr = [ws for ws in live if set(p.lower() for p in ws["prs"]) & set(entry["pr_refs"])]
    if len(by_pr) == 1:
        return by_pr[0]["id"], [], "pr"
    repo = (entry.get("repo") or "").lower()
    by_repo = [ws for ws in live if repo and repo in ws["repos"]]
    by_branch = [ws for ws in by_repo if set(ws["branches"]) & set(entry["owned_branches"])]
    if len(by_branch) == 1:
        return by_branch[0]["id"], [], "branch"
    # A repo alone never claims a session: a repo with one live handoff would otherwise take every unrelated
    # session in it (FASTQ work landing in the OCS cost handoff), fold it in nightly, and keep it out of
    # proposals. Matching repos only make a handoff a candidate, which `match` reports for an agent to confirm.
    return None, [ws["id"] for ws in (by_branch or by_repo)], "none"


def assign_all(entries, wss):
    """Assign every entry in place. Pass every host's sessions, so a fork joins the handoff listing its sibling
    even when that sibling ran on another host."""
    forks = fork_owners(entries, wss)
    for e in entries:
        e["workstream"], e["candidates"], e["matched_by"] = assign(e, wss, forks)


def read_host_caches(root, skip=None, warn=True):
    """Every host's cached session entries, except host `skip`'s."""
    out = []
    for p in sorted(glob.glob(os.path.join(glob.escape(root), "hosts", "*", "sessions.json"))):
        if os.path.basename(os.path.dirname(p)) == skip:
            continue
        try:
            with open(p) as f:
                out += json.load(f)
        except Exception as e:  # often iCloud still syncing another host's file; the next run picks it up
            if warn:
                print(f"warning: skipped {os.path.relpath(p, root)}: {e}", file=sys.stderr)
    return out


def scan_sessions(root, me):
    """Rescan this host's transcripts (reusing cached entries for unchanged files) and assign each one."""
    hdir = host_dir(root, me)
    cache_path = os.path.join(hdir, "sessions.json")
    cache = {}
    if os.path.isfile(cache_path):
        try:
            cache = {e["id"]: e for e in json.load(open(cache_path))}
        except Exception:
            cache = {}
    wss = workstreams(root)
    real_root = os.path.realpath(root)
    entries = []
    for p in session_files():
        sid = os.path.basename(p)[:-6]
        mtime = os.stat(p).st_mtime_ns
        e = cache.get(sid)
        if not e or e.get("mtime") != mtime or e.get("format") != CACHE_FORMAT:
            s = parse_session(p)
            if not s["prompts"] or not s["cwds"]:
                continue
            e = describe(s)
            e["mtime"] = mtime
        # Skip the merge runs themselves, which start inside the threads folder.
        if os.path.realpath(e["start_dir"] or "/").startswith(real_root):
            continue
        e["host"] = me
        entries.append(e)
    forks = fork_owners(entries + read_host_caches(root, skip=me, warn=False), wss)
    for e in entries:
        e["workstream"], e["candidates"], e["matched_by"] = assign(e, wss, forks)
    entries.sort(key=lambda e: e["end"] or "", reverse=True)
    write_json(cache_path, entries)
    lines = [f"# Sessions on {me}", "", f"Generated by `ws.py sessions` on {now_iso()}. Do not edit.", "",
             "## Unassigned", "", "| Last active | Session | Repo | Title | Candidates |", "|---|---|---|---|---|"]
    for e in entries:
        if not e["workstream"]:
            lines.append(f"| {(e['end'] or '')[:10]} | `{e['id']}` | {e['repo'] or ''} | {cell(e['title'])} | "
                         f"{', '.join(e['candidates'])} |")
    lines += ["", "## Assigned", "", "| Last active | Session | Workstream | Matched by | Title |", "|---|---|---|---|---|"]
    for e in entries:
        if e["workstream"]:
            lines.append(f"| {(e['end'] or '')[:10]} | `{e['id']}` | {e['workstream']} | {e['matched_by']} | "
                         f"{cell(e['title'])} |")
    write_text(os.path.join(hdir, "sessions.md"), "\n".join(lines) + "\n")
    return entries


# ---------- small helpers ----------

def to_dt(ts):
    """Parse an ISO timestamp or date as UTC; None if it cannot be parsed."""
    try:
        return datetime.datetime.fromisoformat(ts.rstrip("Z")).replace(tzinfo=datetime.timezone.utc)
    except (ValueError, AttributeError):
        return None


def has_new_activity(e, ws, updated):
    """True when a session has activity that the handoff has not folded in yet."""
    end = e.get("end") or ""
    if e.get("matched_by") != "listed":
        return end[:10] >= updated[:10]  # `updated` is a date, so same-day sessions count
    folded = ws["folded"].get(e["id"]) or ws["folded"].get(e["id"][:8])
    if not folded:
        return end[:10] > updated[:10]  # listed without a time: only later days count
    if "T" not in folded:
        return end[:10] > folded
    end_dt, folded_dt = to_dt(end), to_dt(folded)
    return bool(end_dt and folded_dt and end_dt > folded_dt + RESUME_GRACE)


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today():
    return datetime.date.today().isoformat()


def cell(t, n=90):
    t = re.sub(r"\s+", " ", t or "").strip()
    t = (t[:n] + "…") if len(t) > n else t
    return t.replace("|", "\\|")


def write_text(path, text):
    """Write atomically through a uniquely named temporary file, so parallel writers never share one."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix="." + os.path.basename(path) + ".",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write_json(path, data):
    write_text(path, json.dumps(data, indent=1) + "\n")


def need_root():
    root, _ = threads_dir()
    if not os.path.isdir(root):
        sys.exit(f"threads folder not found: {root}\nRun `ws.py init` first, or set $AGENT_THREADS_HOME.")
    return root


def vault_relative(root):
    """Path of root relative to the Obsidian vault containing it, or None."""
    d = root
    while d != os.path.dirname(d):
        if os.path.isdir(os.path.join(d, ".obsidian")):
            return os.path.relpath(root, d)
        d = os.path.dirname(d)
    return None


# ---------- commands ----------

def cmd_where(a):
    root, source = threads_dir()
    print(json.dumps(dict(threads=root, threads_source=source, exists=os.path.isdir(root), host=host(),
                          merge_host=merge_host(root) if os.path.isdir(root) else None,
                          projects=PROJECTS), indent=1))


def cmd_init(a):
    root, source = threads_dir()
    me = host()
    conf_path = os.path.join(root, ".workstreams.conf")
    hosts = os.path.join(root, "hosts")
    others = sorted(d for d in os.listdir(hosts) if d != me and os.path.isdir(os.path.join(hosts, d))) \
        if os.path.isdir(hosts) else []
    if not os.path.exists(conf_path) and others and not a.merge_host:
        # Probably iCloud has not brought the file over yet; guessing would make this a second merge host.
        sys.exit(f"other hosts ({', '.join(others)}) already use this threads folder, but .workstreams.conf is "
                 f"missing.\nWait for iCloud to sync it, or pass --merge-host <host> to name the merge host.")
    host_dir(root, me)
    if not os.path.exists(conf_path):
        write_text(conf_path, "# Shared settings for the workstreams skill.\n"
                              "# merge_host: the one host whose nightly run folds digests into handoffs.\n"
                              f"merge_host={a.merge_host or me}\n")
    dash = os.path.join(root, "DASHBOARD.md")
    if not os.path.exists(dash):
        rel = vault_relative(root)
        text = open(os.path.join(TEMPLATES, "DASHBOARD.md")).read()
        write_text(dash, text.replace("{{VAULT_PATH}}", rel or "."))
        if rel is None:
            print("note: threads folder is not inside an Obsidian vault; DASHBOARD.md queries need editing")
    print(f"threads folder: {root} (from {source})\nhost: {me}\nmerge host: {merge_host(root)}")


def cmd_new(a):
    root = need_root()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*", a.id):
        sys.exit("workstream id must look like area/slug (lowercase letters, digits and dashes)")
    if a.id.split("/")[0] in RESERVED:
        sys.exit(f"'{a.id.split('/')[0]}' is reserved for ws.py's own files; pick another area")
    path = os.path.join(root, a.id + ".md")
    if os.path.exists(path):
        sys.exit(f"already exists: {path}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fm, body, _ = read_doc(os.path.join(TEMPLATES, "handoff.md"))
    fm.update(title=a.title, repos=[r.lower() for r in a.repo], branches=a.branch, updated=today(), host=host())
    write_doc(path, fm, body.replace("{{TITLE}}", a.title))
    print(path)


def cmd_list(a):
    wss = workstreams(need_root())
    if a.json:
        print(json.dumps([dict(id=w["id"], path=w["path"], **{k: w["fm"].get(k) for k in
                          ("title", "status", "repos", "branches", "prs", "next", "updated", "moved_to")})
                          for w in wss], indent=1))
        return
    for w in wss:
        fm = w["fm"]
        print(f"{w['id']:<40} {w['status']:<9} {scalar(fm.get('updated')):<11} {scalar(fm.get('title'))}"
              f"  repos={','.join(w['repos'])} branches={','.join(w['branches'])}")


def cmd_match(a):
    cwd = os.path.abspath(a.cwd or os.getcwd())
    top = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip()
    root = WT_RE.sub(r"\1", top) if top else None
    branch = subprocess.run(["git", "-C", cwd, "branch", "--show-current"], capture_output=True, text=True).stdout.strip()
    repo_full = github_repo(root) if root else None
    repo = repo_full.split("/")[-1] if repo_full else None
    entry = dict(id="", repo=repo, owned_branches=[branch] if branch and not SHARED_BRANCH.match(branch) else [],
                 pr_refs=[])
    wsid, candidates, how = assign(entry, workstreams(need_root()))
    print(json.dumps(dict(repo=repo, branch=branch, match=wsid, matched_by=how, candidates=candidates), indent=1))


def cmd_summarize(a):
    for prefix in a.ids:
        p = find_session(prefix)
        if not p:
            print(f"## {prefix}\n\nNot found on this host (or the prefix is ambiguous).\n")
            continue
        s = parse_session(p, full=True)
        d = describe(s)
        prompts = [p for i, p in enumerate(s["prompts"]) if i == 0 or p != s["prompts"][i - 1]]
        shown = prompts if len(prompts) <= 12 else prompts[:4] + ["…"] + prompts[-8:]
        claude_dir = os.path.dirname(PROJECTS)
        files = [f for f in s["files"] if not f.startswith(claude_dir + "/")]
        files_txt = ", ".join(f.replace(HOME, "~") for f in files[:15]) + (f" and {len(files) - 15} more" if len(files) > 15 else "")
        print(f"## {d['title']}\n")
        print(f"- session: `{d['id']}` on {host()}, last active {(d['end'] or '')[:16]}Z")
        print(f"- started in: `{d['start_dir']}`  repo: {d['repo_full'] or 'unknown'}")
        print(f"- branches: {', '.join(d['owned_branches']) or 'none of its own'}")
        print(f"- PRs mentioned: {', '.join(d['pr_refs']) or 'none'}")
        print(f"- files changed: {files_txt or 'none'}")
        print(f"- outcome: {d['status'] or 'no status line'} {d['status_text']}")
        print("\n### Prompts\n")
        for t in shown:
            print("- " + re.sub(r"\s+", " ", t)[:500])
        print("\n### Final reply (last 2000 characters)\n")
        print(s["final_reply"][-2000:] + "\n")


def cmd_sessions(a):
    root = need_root()
    entries = scan_sessions(root, host())
    print(f"{len(entries)} sessions, {sum(1 for e in entries if not e['workstream'])} unassigned")


def cmd_digest(a):
    root = need_root()
    me = host()
    hdir = host_dir(root, me)
    stamp = os.path.join(hdir, "last-run")
    since = a.since or (open(stamp).read().strip() if os.path.isfile(stamp) else
                        (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ"))
    started = now_iso()
    entries = [e for e in scan_sessions(root, me) if (e["end"] or "") > since]
    if entries:
        groups = {}
        for e in entries:
            groups.setdefault(e["workstream"] or "unassigned", []).append(e)
        lines = [f"---\nhost: {me}\nsince: {since}\ncreated: {started}\nsessions: {len(entries)}\n---",
                 f"# {me}: activity since {since[:16].replace('T', ' ')} UTC", ""]
        for ws in sorted(groups, key=lambda k: (k == "unassigned", k)):
            lines += [f"## {ws}", ""]
            for e in groups[ws]:
                lines += [f"### {e['title']}", "",
                          f"- session: `{e['id']}`, last active {(e['end'] or '')[:16]}Z, {e['prompts']} prompts",
                          f"- repo: {e['repo_full'] or 'unknown'}; branches: {', '.join(e['owned_branches']) or 'none of its own'}"]
                if e["pr_refs"]:
                    lines.append(f"- PRs mentioned: {', '.join(e['pr_refs'])}")
                if ws == "unassigned" and e["candidates"]:
                    lines.append(f"- candidates: {', '.join(e['candidates'])}")
                lines.append(f"- outcome: {e['status'] or 'no status line'} {e['status_text']}".rstrip())
                if e["waiting"]:
                    lines.append("- **waiting on you**")
                lines += [f"- last prompt: {cell(e['last_prompt'], 300)}", "", "Final reply excerpt:", "",
                          "> " + re.sub(r"\n+", "\n> ", e["final_excerpt"].strip() or "(none)"), ""]
        base = os.path.join(hdir, f"digest-{started[:10]}-{started[11:13]}{started[14:16]}{started[17:19]}")
        path, n = base + ".md", 1
        while os.path.exists(path):  # never overwrite: a merged digest keeps its name in merged.txt
            n += 1
            path = f"{base}-{n}.md"
        write_text(path, "\n".join(lines) + "\n")
        print(path)
    else:
        print(f"nothing new on {me} since {since}")
    write_text(stamp, started + "\n")


def merged_set(root):
    path = os.path.join(root, "hosts", "merged.txt")
    return set(l.strip() for l in open(path)) if os.path.isfile(path) else set()


def cmd_pending(a):
    root = need_root()
    done = merged_set(root)
    # Oldest first across all hosts: file names start with the creation time.
    for p in sorted(glob.glob(os.path.join(glob.escape(root), "hosts", "*", "digest-*.md")), key=os.path.basename):
        rel = os.path.relpath(p, root)
        if rel not in done:
            print(p)


def cmd_mark_merged(a):
    root = need_root()
    me = host()
    if merge_host(root) != me:  # also when .workstreams.conf is missing, for instance not synced yet
        sys.exit(f"only the merge host ({merge_host(root) or 'not set'}) records merges; this is {me}")
    done = merged_set(root)
    with open(os.path.join(root, "hosts", "merged.txt"), "a") as f:
        for p in a.paths:
            rel = os.path.relpath(os.path.abspath(p), root)
            if rel not in done:
                f.write(rel + "\n")
                done.add(rel)


def pr_state(ref):
    m = re.fullmatch(r"([\w.-]+/[\w.-]+)#(\d+)", ref.strip())
    if not m:
        return None
    try:
        r = subprocess.run(["gh", "pr", "view", m.group(2), "-R", m.group(1), "--json",
                            "state,isDraft,reviewDecision,url"], capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout) if r.returncode == 0 else None
    except Exception:
        return None


def moved_target_exists(moved_to):
    """moved_to is `repo-name:path/in/repo` or a filesystem path. Returns None when it cannot be checked here."""
    if ":" in moved_to and not moved_to.startswith(("/", "~")):
        repo, rel = moved_to.split(":", 1)
        for base in (os.path.join(HOME, "workspace", repo), *glob.glob(os.path.join(HOME, "workspace", "*", repo))):
            if os.path.isdir(base):
                return os.path.exists(os.path.join(base, rel))
        return None
    return os.path.exists(os.path.expanduser(moved_to))


def load_sessions(root, wss):
    """Every host's cached sessions, one copy per session, re-matched against the given handoffs."""
    latest = {}
    for e in read_host_caches(root):
        # A renamed host leaves an older copy of each session behind; keep the most recent copy.
        if e["id"] not in latest or (e.get("end") or "") > (latest[e["id"]].get("end") or ""):
            latest[e["id"]] = e
    out = list(latest.values())
    assign_all(out, wss)  # other hosts' cached assignments may predate the current handoffs
    return out


def cmd_index(a):
    root = need_root()
    me = host()
    scan_sessions(root, me)
    wss = workstreams(root)
    all_sessions = load_sessions(root, wss)
    by_ws = {}
    for e in all_sessions:
        if e.get("workstream"):
            by_ws.setdefault(e["workstream"], []).append(e)
    today_d = datetime.date.today()
    rows = []
    for ws in wss:
        fm = dict(ws["fm"])
        status = ws["status"]
        flags, summary = [], []
        for ref in ws["prs"] if status != "dismissed" else []:  # dismissed gets no flags, so skip the gh calls
            st = pr_state(ref)
            if not st:
                summary.append(f"{ref} ?")
                continue
            word = "draft" if st.get("isDraft") and st["state"] == "OPEN" else st["state"].lower()
            decision = (st.get("reviewDecision") or "").lower().replace("_", " ")
            summary.append(f"{ref} {word}" + (f" ({decision})" if decision and st["state"] == "OPEN" else ""))
            if st["state"] == "OPEN":
                if st.get("reviewDecision") == "CHANGES_REQUESTED":
                    flags.append("changes-requested")
                elif st.get("reviewDecision") == "APPROVED":
                    flags.append("approved-not-merged")
        if ws["prs"] and status in FLAGGED and all(s.split()[-1] in ("merged", "closed") for s in summary):
            flags.append("prs-all-merged")
        try:
            idle = (today_d - datetime.date.fromisoformat(scalar(fm.get("updated"))[:10])).days
        except ValueError:
            idle = None
        if status in FLAGGED and idle is not None and idle > STALE_DAYS:
            flags.append("stale")
        sess = sorted(by_ws.get(ws["id"], []), key=lambda e: e.get("end") or "")
        # A moved handoff still claims its sessions, so they are not proposed again, but its repo copy tracks them.
        tracked = status not in CLOSED and not fm.get("moved_to")
        if tracked and sess and sess[-1].get("waiting"):
            flags.append("needs-input")
        updated = scalar(fm.get("updated"))
        if tracked and any(has_new_activity(e, ws, updated) for e in sess):
            flags.append("new-activity")
        if fm.get("moved_to") and status != "dismissed" and moved_target_exists(scalar(fm["moved_to"])) is False:
            flags.append("moved-target-missing")
        flags = list(dict.fromkeys(flags))
        # Re-read just before writing: a save may have changed the file during the PR checks above.
        # The file is written only when pr_summary or flags change, so a quiet night leaves every handoff alone
        # and cannot collide in iCloud with an unsynced edit from another host.
        problems = read_doc(ws["path"])[2]
        if problems:
            print(f"warning: not updating {ws['id']}: header lines ws.py cannot parse: {problems[:3]}", file=sys.stderr)
        else:
            set_machine_keys(ws["path"], dict(pr_summary=summary, flags=flags))
        rows.append((ws, fm, status, flags, summary, idle))

    lines = ["# Workstreams index", "",
             f"Generated by `ws.py index` on {me} at {now_iso()}. Do not edit; change the handoff files instead.", "",
             "## By repo", ""]
    repo_map = {}
    for ws, fm, status, *_ in rows:
        if status not in CLOSED and not fm.get("moved_to"):
            for r in ws["repos"]:
                repo_map.setdefault(r, []).append(ws["id"])
    for r in sorted(repo_map):
        lines.append(f"- {r}: {', '.join(repo_map[r])}")
    lines += ["", "## Workstreams", "", "| Workstream | Status | Updated | Flags | Branches | Title |", "|---|---|---|---|---|---|"]
    for ws, fm, status, flags, summary, idle in sorted(rows, key=lambda r: (STATUS_ORDER.get(r[2], 5), r[0]["id"])):
        lines.append(f"| [[{ws['id']}]] | {status}{' (moved)' if fm.get('moved_to') else ''} | {scalar(fm.get('updated'))} | "
                     f"{', '.join(flags)} | {', '.join(map(str, ws['branches']))} | {cell(scalar(fm.get('title')))} |")
    unassigned = {}
    for e in all_sessions:
        if not e.get("workstream"):
            unassigned[e.get("host", "?")] = unassigned.get(e.get("host", "?"), 0) + 1
    lines += ["", "## Unassigned sessions", ""]
    lines += [f"- {h}: {n} (see `hosts/{h}/sessions.md`)" for h, n in sorted(unassigned.items())] or ["- none"]
    write_text(os.path.join(root, "INDEX.md"), "\n".join(lines) + "\n")
    print(f"indexed {len(rows)} workstreams; flagged: " +
          (", ".join(f"{r[0]['id']} ({', '.join(r[3])})" for r in rows if r[3]) or "none"))


# ---------- proposals ----------

def slugify(text, n=50):
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    if len(s) > n:
        s = s[:n].rsplit("-", 1)[0] if "-" in s[:n] else s[:n]
    return s.strip("-")


def outcome(e):
    if e.get("status"):
        return f"{e['status']}: {e.get('status_text') or ''}".strip()
    tail = cell((e.get("final_excerpt") or "")[-300:], 300)
    return f"no status line; final reply ends: {tail}" if tail else "no status line"


def find_proposals(root, days=PROPOSE_DAYS):
    """Groups of recent unassigned sessions that look like one workstream, most recent first.

    Sessions join a group when they share a fork key, a repo and non-shared branch, or a PR.
    A group is proposed when it has two or more sessions, or mentions a PR that is still open.
    Sessions listed in any handoff, of any status, and their forks are assigned, so they never reach a group."""
    wss = workstreams(root)
    cutoff = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    pool = [e for e in load_sessions(root, wss) if not e.get("workstream") and (e.get("end") or "") >= cutoff]

    def prs_of(e):
        refs = e.get("pr_refs") or []
        return refs if len(refs) <= PR_GROUP_MAX else []

    parent = list(range(len(pool)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first = {}
    for i, e in enumerate(pool):
        repo = (e.get("repo") or "").lower()
        keys = [("fork", e["fork"])] if e.get("fork") else []
        keys += [("branch", repo, b) for b in e.get("owned_branches") or [] if repo and not SHARED_BRANCH.match(b)]
        keys += [("pr", r.lower()) for r in prs_of(e)]
        for k in keys:
            if k in first:
                parent[find(i)] = find(first[k])
            else:
                first[k] = i
    groups = {}
    for i, e in enumerate(pool):
        groups.setdefault(find(i), []).append(e)

    open_prs = {}

    def is_open(ref):
        if ref not in open_prs:
            st = pr_state(ref)  # None when gh fails, which counts as not open
            open_prs[ref] = bool(st and st.get("state") == "OPEN")
        return open_prs[ref]

    cands = []
    for g in groups.values():
        g.sort(key=lambda e: (e.get("end") or "", e["id"]), reverse=True)
        prs = list(dict.fromkeys(r.lower() for e in g for r in prs_of(e)))
        if len(g) < 2 and not any(is_open(r) for r in prs):
            continue
        # Counted most recent session first, so ties go to the most recent one.
        repos = collections.Counter(e["repo"].lower() for e in g if e.get("repo"))
        branches = collections.Counter(b for e in g for b in dict.fromkeys(e.get("owned_branches") or [])
                                       if not SHARED_BRANCH.match(b))
        cands.append(dict(id=None, repos=[r for r, _ in repos.most_common()],
                          branches=[b for b, _ in branches.most_common()], prs=prs,
                          sessions=[dict(id=e["id"], title=e.get("title") or "", host=e.get("host") or "?",
                                         end=e.get("end"), last_prompt=e.get("last_prompt") or "",
                                         outcome=outcome(e)) for e in g]))
    cands.sort(key=lambda c: (c["sessions"][0]["end"] or "", c["sessions"][0]["id"]), reverse=True)
    taken = {ws["id"] for ws in wss}
    for c in cands:
        area = slugify(c["repos"][0] if c["repos"] else "") or "misc"
        if area in RESERVED:
            area += "-work"
        slug = (slugify(c["branches"][0]) if c["branches"] else "") or slugify(c["sessions"][0]["title"]) \
            or "session-" + c["sessions"][0]["id"][:8]
        base = wid = f"{area}/{slug}"
        n = 1
        while wid in taken or os.path.exists(os.path.join(root, wid + ".md")):
            n += 1
            wid = f"{base}-{n}"
        taken.add(wid)
        c["id"] = wid
    return cands


def cmd_proposals(a):
    root = need_root()
    scan_sessions(root, host())
    cands = find_proposals(root, a.days)
    if a.json:
        print(json.dumps(cands, indent=1))
        return
    for c in cands:
        print(f"{c['id']}  ({len(c['sessions'])} sessions)  repos={','.join(c['repos'])} "
              f"branches={','.join(c['branches'])} prs={','.join(c['prs'])}")
        for e in c["sessions"]:
            print(f"  `{e['id']}` ({e['host']}, {(e['end'] or '')[:16]}Z) {cell(e['title'], 70)}")
    if not cands:
        print(f"nothing to propose from the last {a.days} days")


def cmd_propose(a):
    root = need_root()
    me = host()
    if merge_host(root) != me:  # also when .workstreams.conf is missing, for instance not synced yet
        sys.exit(f"only the merge host ({merge_host(root) or 'not set'}) creates proposals; this is {me}")
    scan_sessions(root, me)
    tmpl_fm, tmpl_body, _ = read_doc(os.path.join(TEMPLATES, "handoff.md"))
    for c in find_proposals(root, a.days):
        path = os.path.join(root, c["id"] + ".md")
        if os.path.exists(path):  # find_proposals already skips existing ids; never overwrite a handoff
            continue
        title = re.sub(r"\s+", " ", c["sessions"][0]["title"]).strip() or c["id"]
        fm = dict(tmpl_fm)
        fm.update(title=title, status="proposed", repos=c["repos"], branches=c["branches"], prs=c["prs"],
                  updated=today(), host=me)
        # Sessions lines use the format the skill documents, so they count as listed and folded in.
        lines = ["## Sessions", ""]
        lines += [f"- `{e['id']}` ({e['host']}, {(e['end'] or '')[:16]}Z): {cell(e['title'])}" for e in c["sessions"]]
        lines += ["", "## Evidence", "",
                  f"Written by `ws.py propose` on {today()} from the session caches, most recent session first.", ""]
        for e in c["sessions"]:
            lines += [f"### {cell(e['title'])}", "", f"- session: `{e['id']}`",
                      f"- last prompt: {cell(e['last_prompt'], 300)}", f"- outcome: {e['outcome']}", ""]
        body = tmpl_body.replace("{{TITLE}}", title).split("## Sessions")[0]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_doc(path, fm, body + "\n".join(lines))
        print(path)


def cmd_unfilled(a):
    """Proposals the fill step has not done yet, chosen from state so a failed nightly agent is retried."""
    for w in workstreams(need_root()):
        if w["status"] == "proposed" and not scalar(w["fm"].get("next")).strip():
            print(w["path"])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("where")
    for simple in ("threads-dir", "host", "merge-host"):
        sub.add_parser(simple)
    p = sub.add_parser("init"); p.add_argument("--merge-host")
    p = sub.add_parser("new"); p.add_argument("id"); p.add_argument("--title", required=True)
    p.add_argument("--repo", action="append", default=[]); p.add_argument("--branch", action="append", default=[])
    p = sub.add_parser("list"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("match"); p.add_argument("--cwd")
    p = sub.add_parser("summarize"); p.add_argument("ids", nargs="+")
    sub.add_parser("sessions")
    p = sub.add_parser("digest"); p.add_argument("--since")
    sub.add_parser("pending")
    p = sub.add_parser("mark-merged"); p.add_argument("paths", nargs="+")
    sub.add_parser("index")
    p = sub.add_parser("proposals"); p.add_argument("--days", type=int, default=PROPOSE_DAYS)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("propose"); p.add_argument("--days", type=int, default=PROPOSE_DAYS)
    sub.add_parser("unfilled")
    a = ap.parse_args()
    if a.cmd == "threads-dir":
        print(threads_dir()[0])
    elif a.cmd == "host":
        print(host())
    elif a.cmd == "merge-host":
        print(merge_host(threads_dir()[0]))
    else:
        globals()["cmd_" + a.cmd.replace("-", "_")](a)


if __name__ == "__main__":
    main()
