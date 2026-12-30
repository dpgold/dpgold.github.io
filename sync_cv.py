"""Refresh the public CV, Grants and Op-eds from DirDash's CV tab (the master copy).

    py sync_cv.py           show what would change, write nothing
    py sync_cv.py --apply   write data/cv.json, data/grants.json, data/opeds.json and Goldman-CV.pdf
    py sync_cv.py --publish by hand, only when Dana asks (never scheduled): if anything changed, apply, bump the version, build, commit and push
    py sync_cv.py --incoming DirDash's "Refresh GitHub CV" button (runs in .github/workflows/cv-refresh.yml): publish
                            incoming/cv.json, the cleaned CV and its print page that DirDash sent, then delete it

Source: last night's DirDash backup (private repo dpgold/dirdash-backups), so an edit made in
DirDash today shows up tomorrow. The PDF is laid out by DirDash's own print code (../dg-dirdash/cv.js).
data/cv.json is the public copy: public_copy() decides what is held back.
"""
import copy, datetime, difflib, json, os, pathlib, re, subprocess, sys, tempfile, time

ROOT = pathlib.Path(__file__).parent
DATA = ROOT / "data"
DIRDASH = ROOT.parent / "dg-dirdash"
BACKUP = "repos/dpgold/dirdash-backups/contents/dirdash-auto-site-backup-netlify-data.json"
INCOMING = ROOT / "incoming" / "cv.json"
BUTTON = "--incoming" in sys.argv
PUBLISH = BUTTON or "--publish" in sys.argv
APPLY = PUBLISH or "--apply" in sys.argv
MAX_REMOVED = 10                          # more CV entries than this vanishing at once is a fault, not an edit
CHANGES = []

# Entries held back from the public copy, by DirDash entry id. This repo is public: do not describe them here.
HOLD = {"nmxxlhs7eznyn"}
MIN_GRANT = 400_000                       # the Grants tab lists major awards only
NOT_ON_GRANTS_TAB = {"grants-fl"}         # industry contract (Pfizer)
NOT_OPEDS = re.compile(r"Authors Reply|^Response to|^Review of|revisited|^Surveys identify|^Use of Physician Services", re.I)

norm = lambda s: re.sub(r"[^a-z0-9]", "", str(s or "").lower())
like = lambda a, b: difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()
dollars = lambda s: int(re.sub(r"\D", "", s or "") or 0)


def note(line):
    CHANGES.append(line)
    print("  " + line)


def leaves(cv):
    for s in cv["sections"]:
        yield from s.get("children") or [s]


def section(cv, sid):
    return next(s["entries"] for s in leaves(cv) if s["id"] == sid)


def find_cv(o):
    if isinstance(o, str) and '"boldNames"' in o:
        o = json.loads(o)
    if isinstance(o, dict):
        if "sections" in o and "boldNames" in o:
            return o
        for v in o.values():
            if r := find_cv(v):
                return r


def fetch():
    raw = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw", BACKUP],
                         capture_output=True, check=True).stdout.decode("utf-8")
    cv = find_cv(json.loads(raw))
    if not cv:
        sys.exit("No CV found in the DirDash backup")
    return cv


def public_copy(cv):
    cv = copy.deepcopy(cv)
    for s in leaves(cv):
        keep = []
        for e in s["entries"]:
            if e["id"] in HOLD:
                continue
            if s["id"] == "social" and "@" in e.get("text", ""):          # no e-mail address
                continue
            if "==" in e.get("sponsor", ""):                             # working notes: "==Details forthcoming== $x"
                e["sponsor"] = re.sub(r";\s*==[^=]+==\s*\$[\d,]+", "", e["sponsor"])
                e["sponsor"] = re.sub(r"(\([A-Z0-9]+) \$[\d,]+\)", r"\1)", e["sponsor"])
            keep.append(e)
        s["entries"] = keep
        s.pop("rev", None)
    for k in ("updatedBy", "migrations"):
        cv.pop(k, None)
    text = json.dumps(cv, ensure_ascii=False)
    if m := re.search(r"==[^=\"]+==|[\w.+-]+@[\w-]+\.\w+", text):
        sys.exit(f"Not safe to publish, still contains: {m.group(0)}")
    return cv


def cv_changes(old, new):
    if not old:
        print("CV: no earlier public copy to compare with")
        return
    key = lambda e: json.dumps({k: v for k, v in e.items() if k != "id"}, ensure_ascii=False, sort_keys=True)
    name = lambda e: " ".join(str(e.get(k, "")) for k in ("years", "year", "title", "text", "name")).strip()[:110]
    a = {(s["id"], e["id"]): e for s in leaves(old) for e in s["entries"]}
    b = {(s["id"], e["id"]): e for s in leaves(new) for e in s["entries"]}
    for k in b.keys() - a.keys(): note(f"CV added   [{k[0]}] {name(b[k])}")
    for k in a.keys() - b.keys(): note(f"CV removed [{k[0]}] {name(a[k])}")
    for k in a.keys() & b.keys():
        if key(a[k]) != key(b[k]): note(f"CV changed [{k[0]}] {name(b[k])}")


def sync_grants(cv, G):
    src, used = section(cv, "grants"), set()
    by_id = {e["id"]: e for e in src}
    for g in G:
        e = by_id.get(g.get("cv_id")) or max(src, key=lambda x: like(g["title"], x.get("title")))
        if not g.get("cv_id") and like(g["title"], e.get("title")) < 0.6:
            print(f'  GRANT not in DirDash, left alone: {g["title"][:70]}')
            continue
        used.add(e["id"])
        new = dict(cv_id=e["id"], years=e["years"].replace("-", "–"), amount=dollars(e["amount"]),
                   role="Co-PI" if e.get("role") == "Co-PI" else "")
        diff = [f"{k} {g.get(k) or '-'} → {v or '-'}" for k, v in new.items() if k != "cv_id" and g.get(k) != v]
        if diff: note(f'GRANT {g["title"][:55]}: {"; ".join(diff)}')
        g.update(new)
    for e in src:
        amt = dollars(e["amount"])
        if e["id"] in used or e["id"] in NOT_ON_GRANTS_TAB or amt < MIN_GRANT: continue
        sp = re.sub(r"\s*\([A-Z0-9; ]+\)$", "", e["sponsor"])
        if m := re.match(r"(.+?),? \(?[Pp]rime sponsor is (.+?)\)?$", sp): sp = f"{m[2]} (via {m[1]})"
        fed = bool(re.search(r"National Institute|National Cancer|NIH|Medicare|Healthcare Research|Science Foundation", sp))
        G.append(dict(years=e["years"].replace("-", "–"), title=e["title"], sponsor=sp, amount=amt,
                      role="Co-PI" if e.get("role") == "Co-PI" else "", federal=fed, cv_id=e["id"]))
        note(f'GRANT added: {e["title"][:70]} | {sp} | ${amt:,} | {"Federal" if fed else "Non-Federal"}')
    G.sort(key=lambda g: (-int(g["years"][:4]), -g["amount"]))
    return G


def sync_opeds(cv, O):
    link = lambda u: re.sub(r"^https?://(www\.)?|[?#].*$|/+$", "", (u or "").lower())
    for e in section(cv, "editorials"):
        t = e.get("title") or ""
        try: when = datetime.datetime.strptime(e.get("date", ""), "%B %d, %Y")
        except ValueError: continue                                       # journal citation, not a dated op-ed
        if NOT_OPEDS.search(t): continue
        if any(link(e.get("url")) == link(o["url"]) and o["url"] or like(t, o["title"]) > 0.8 for o in O): continue
        o = dict(authors=e["authors"].rstrip("."), title=t, outlet=e["outlet"], date=e["date"], year=when.year,
                 url=e.get("url", ""), id=max(x["id"] for x in O) + 1)
        at = next((i for i, x in enumerate(O) if x["year"] < when.year or (x["year"] == when.year and when_of(x) < when)), len(O))
        O.insert(at, o)
        note(f'OP-ED added: {o["date"]} | {o["outlet"]} | {t[:80]}')
    return O


def when_of(o):
    for f in ("%B %d, %Y", "%b %d, %Y"):
        try: return datetime.datetime.strptime(re.sub(r"\s+", " ", o["date"]).strip(), f)
        except ValueError: pass
    return datetime.datetime(o["year"], 1, 1)


def print_page(cv, tmp):
    # Run DirDash's cv.js with our document in place of the one it would load, and take its print HTML.
    js = (DIRDASH / "cv.js").read_text(encoding="utf-8")
    slot = "let cv = null;"
    if slot not in js: sys.exit("dg-dirdash/cv.js has changed: cannot find where to put the document")
    (tmp / "cv.json").write_text(json.dumps(cv, ensure_ascii=False), encoding="utf-8")
    ids = [s["id"] for s in cv["sections"]] + [s["id"] for s in leaves(cv)]
    (tmp / "run.js").write_text(
        "const fs=require('fs');globalThis.window=globalThis;"
        "globalThis.localStorage={getItem:()=>null,setItem(){}};\n"
        f"globalThis.__CV=JSON.parse(fs.readFileSync({json.dumps(str(tmp / 'cv.json'))},'utf8'));\n"
        + js.replace(slot, "let cv = globalThis.__CV;", 1) +
        f"\nfs.writeFileSync({json.dumps(str(tmp / 'out.html'))},window.cvDebug.buildPrintHtml(new Set({json.dumps(ids)})));",
        encoding="utf-8")
    subprocess.run(["node", str(tmp / "run.js")], check=True)
    return (tmp / "out.html").read_text(encoding="utf-8")


def make_pdf(cv, out, page=None):
    """Print the CV to `out`. Returns the date printed at its top, which the CV tab repeats."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp = pathlib.Path(tmp)
        page = page or print_page(cv, tmp)
        (tmp / "cv.html").write_text(page, encoding="utf-8")
        browser = next(p for p in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                                   r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe") if os.path.exists(p))
        pdf = tmp / "cv.pdf"
        subprocess.run([browser, "--headless=new", "--disable-gpu", f"--user-data-dir={tmp / 'profile'}", "--no-pdf-header-footer",
                        f"--print-to-pdf={pdf}", (tmp / "cv.html").as_uri()], check=True, capture_output=True, timeout=90)
        for _ in range(20):
            if pdf.exists() and pdf.stat().st_size: break
            time.sleep(0.5)
        out.write_bytes(pdf.read_bytes())
    return re.search(r"Curriculum Vitae · ([A-Z][a-z]+ \d{4})<", page).group(1)


load = lambda n: json.loads((DATA / n).read_text(encoding="utf-8")) if (DATA / n).exists() else None
save = lambda n, d: (DATA / n).write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")

def git(*a):
    return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True, encoding="utf-8", check=True).stdout.strip()


def publish():
    b = ROOT / "build.py"
    t = b.read_text(encoding="utf-8")
    major, minor, patch = map(int, re.search(r'VERSION = "(\d+)\.(\d+)\.(\d+)"', t).groups())
    ver = f"{major}.{minor}.{patch + 1}"
    t = re.sub(r'VERSION = "[\d.]+"', f'VERSION = "{ver}"', t, count=1)
    t = re.sub(r'(?m)^UPDATED = "[^"]+"', f'UPDATED = "{datetime.date.today():%B %Y}"', t, count=1)
    b.write_text(t, encoding="utf-8")
    subprocess.run([sys.executable, "-X", "utf8", str(b)], check=True)
    git("add", "-A")
    git("commit", "-q", "-m", f"{'CV refresh from the DirDash button' if BUTTON else 'CV refresh from the DirDash backup'} (v{ver})")
    git("push", "-q")
    print(f"PUBLISHED v{ver} with {len(CHANGES)} change(s)")


if PUBLISH and not BUTTON:
    if git("status", "--porcelain"): sys.exit("STOPPED: the site folder has uncommitted changes")
    git("pull", "-q", "--ff-only")
    subprocess.run(["git", "-C", str(DIRDASH), "pull", "-q", "--ff-only"], check=True)

page = None
if BUTTON:
    sent = json.loads(INCOMING.read_text(encoding="utf-8"))
    cv, page = public_copy(sent["cv"]), sent["html"]
    if re.search(r"mailto:|[\w.+-]+@[\w-]+\.\w+|cv-tbd\">", page): sys.exit("STOPPED: the print page is not clean")
else:
    cv = public_copy(fetch())
print("DirDash CV last edited", cv.get("updatedAt", "?")[:10])
cv_changes(load("cv.json"), cv)
grants = sync_grants(cv, load("grants.json"))
opeds = sync_opeds(cv, load("opeds.json"))
removed = sum(c.startswith("CV removed") for c in CHANGES)
if removed > MAX_REMOVED:
    sys.exit(f"STOPPED: {removed} CV entries would disappear. Nothing written.")
if PUBLISH and not CHANGES and not BUTTON:
    print("NO CHANGES since the last refresh. Nothing published.")
elif APPLY:
    cv["pdfDate"] = make_pdf(cv, ROOT / "Goldman-CV.pdf", page)
    if BUTTON: INCOMING.unlink()
    save("cv.json", cv); save("grants.json", grants); save("opeds.json", opeds)
    if PUBLISH: publish()
    else: print("Written. Next: bump VERSION in build.py, py build.py, check, commit, push.")
else:
    print("Nothing written. Add --apply to write.")
